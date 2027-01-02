"""Content-hash keyed cache for duplication token streams + windows.

Tokenizing every file (a full tree-sitter re-parse plus a pure-Python
leaf walk) and re-rolling 1M+ window hashes dominates the duplication
pass — and an incremental ``repowise update`` re-pays it for the whole
repo when a single file changed. Both outputs are pure functions of the
file *bytes* and the grammar it is read with (given fixed window size and
pinned hash constants), so they cache safely by the key the detector builds
from the two, so one file's bytes read with another grammar are another entry.

Cached per file: the normalized token-kind sequence and the parallel raw
identifier names (all the verifier ever compares), the non-blank line
count, and the rolling-hash windows as plain tuples (the detector pairs them with the file's *current*
path, which makes hits rename-proof). The minified/token-cap/window-
budget gates in the detector stay live — they re-evaluate against the
cached lengths, so config changes apply to cached entries too.

Best-effort by design: any load/save error degrades to a full
re-tokenize. Each run keeps only the entries it used or created, so deleted
files age out naturally. A run that kept most of the base file writes only
what differs from it (entries added, hashes dropped) to a small delta file
beside it; one whose difference outgrows :data:`_COMPACT_SHARE` of the base
rewrites the base and removes the delta. An update that touched a few files
of a large repository then writes kilobytes, not the whole cache.

Loading reads the base's header and window hashes only (:mod:`.token_store`);
an entry is read when it is asked for.

Entries key on the tokenizing code (:data:`TOKEN_INPUTS`) by fingerprint, so a
scoring change or an analyzer-stamp bump keeps them.
"""

from __future__ import annotations

import contextlib
import secrets
import sys
from collections.abc import Iterator
from operator import itemgetter
from pathlib import Path

import structlog

from repowise.core.cache_seal import dump_sealed_pickle, load_sealed_pickle

from ..source_fingerprint import PARSE_INPUTS, grammar_choices, source_fingerprint
from .token_entry import TokenEntry
from .token_store import Packed, TokenBase, pack, write_base

log = structlog.get_logger(__name__)

#: Bump when the payload's shape changes; tokenizer changes key on the fingerprint.
_CACHE_VERSION = 3
_CACHE_FILENAME = "duplication_cache.pkl"
#: Entries added and hashes dropped since the base file was written.
_DELTA_FILENAME = "duplication_cache_delta.pkl"
#: Bump when the delta payload's shape changes.
_DELTA_VERSION = 1
#: The base is rewritten once the delta holds more changes than this share of
#: its entries. The delta is rewritten whole each run, so this bounds both
#: that write and how much the base can lag behind the live set.
_COMPACT_SHARE = 0.1

#: Every module whose code shapes an entry, relative to ``repowise/core``.
TOKEN_INPUTS: tuple[str, ...] = (
    "analysis/health/duplication/token_entry.py",
    "analysis/health/duplication/tokenizer.py",
    "analysis/health/duplication/rabin_karp.py",
    *PARSE_INPUTS,
)


def tokenizer_fingerprint() -> str:
    """The stamp cached entries must carry to be served.

    The import kinds the tokenizer drops come from ingestion's language
    configs, so their values join the code.
    """
    from .tokenizer import import_kinds_signature

    return source_fingerprint(TOKEN_INPUTS, f"{grammar_choices()}{import_kinds_signature()}")


class DuplicationTokenCache:
    """On-disk ``content_hash -> (kinds, names, nloc, windows)`` store."""

    def __init__(self, cache_dir: Path, window_tokens: int) -> None:
        self._path = Path(cache_dir) / _CACHE_FILENAME
        self._delta_path = Path(cache_dir) / _DELTA_FILENAME
        # The base file this cache loaded or last wrote, and its id, which a
        # delta must name to apply.
        self._base: TokenBase | None = None
        self._base_id: str | None = None
        # (added keys, removed keys) of the delta on disk.
        self._delta_shape: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())
        self._window_tokens = window_tokens
        # Entries held in memory: the delta's, new ones, and base ones read.
        self._entries: dict[str, TokenEntry] = {}
        # Keys used or created this run, in that order.
        self._fresh: dict[str, None] = {}
        self.hits = 0
        self.misses = 0

    # -- lifecycle ---------------------------------------------------------

    def load(self) -> None:
        try:
            header, base = TokenBase.open(self._path, domain=_CACHE_FILENAME)
            if (
                header.get("version") != _CACHE_VERSION
                or header.get("window_tokens") != self._window_tokens
                or header.get("tokenizer") != tokenizer_fingerprint()
            ):
                return
            base_id = header["base_id"]
        except FileNotFoundError:
            return
        except Exception as exc:  # corrupt / unsigned / unreadable -> full tokenize
            log.debug("duplication_cache_load_failed", error=str(exc))
            return
        try:
            delta = load_sealed_pickle(self._delta_path, domain=_DELTA_FILENAME)
            if delta.get("version") != _DELTA_VERSION or delta.get("base_id") != base_id:
                raise ValueError("token cache delta extends another base")
            added: dict[str, TokenEntry] = delta["added"]
            removed: set[str] = delta["removed"]
        except FileNotFoundError:
            added, removed = {}, set()
        except Exception as exc:
            # The newest state is unknown: start cold rather than serve a base
            # whose delta was lost. The next save rewrites the base.
            log.debug("duplication_cache_delta_load_failed", error=str(exc))
            return
        self._base = base
        self._base_id = base_id
        self._delta_shape = (frozenset(added), frozenset(removed))
        self._entries = dict(added)

    def save(self) -> None:
        """Atomically persist the entries used or created this run.

        Writes only the difference from the base file when it is small,
        otherwise rewrites the base and drops the delta.
        """
        try:
            if self._base is not None and not self._base.damaged:
                records = self._base.records
                added = frozenset(k for k in self._fresh if k not in records)
                removed = frozenset(k for k in records if k not in self._fresh)
                if len(added) + len(removed) <= _COMPACT_SHARE * len(records):
                    # Entries are pure functions of their key, so equal
                    # key sets mean the delta on disk already holds this.
                    if self._delta_shape != (added, removed):
                        dump_sealed_pickle(
                            self._delta_path,
                            {
                                "version": _DELTA_VERSION,
                                "base_id": self._base_id,
                                "added": {k: self._entries[k] for k in self._fresh if k in added},
                                "removed": set(removed),
                            },
                            domain=_DELTA_FILENAME,
                        )
                        self._delta_shape = (added, removed)
                    return
            base_id = secrets.token_hex(8)
            written = write_base(
                self._path,
                {
                    "version": _CACHE_VERSION,
                    "window_tokens": self._window_tokens,
                    "tokenizer": tokenizer_fingerprint(),
                    "base_id": base_id,
                },
                self._packed_live(),
                domain=_CACHE_FILENAME,
                before_replace=self.close,
            )
            self._drop_delta(base_id)
            self._base = written
            self._base_id = base_id
            self._delta_shape = (frozenset(), frozenset())
        except Exception as exc:
            log.debug("duplication_cache_save_failed", error=str(exc))
        finally:
            self.close()

    def _packed_live(self) -> Iterator[tuple[str, int, Packed]]:
        """This run's entries as the base stores them.

        One held only by the old base is copied as bytes, never decoded. A
        damaged one is left out, so its file is read again. When another
        process replaced the file, this raises instead: a base short of
        entries must not replace a whole one.
        """
        for key in self._fresh:
            entry = self._entries.get(key)
            if entry is not None:
                yield key, entry[2], pack(entry)
                continue
            record = self._base.records.get(key) if self._base is not None else None
            packed = self._base.packed(key) if record is not None else None
            if packed is not None:
                yield key, record[5], packed
            elif self._base_replaced():
                raise ValueError("token cache base was replaced by another writer")

    def _base_replaced(self) -> bool:
        """Whether the file on disk is no longer the base this cache loaded."""
        try:
            return TokenBase.open(self._path, domain=_CACHE_FILENAME)[0]["base_id"] != self._base_id
        except Exception:
            return True

    def _drop_delta(self, base_id: str) -> None:
        """Remove the delta of the replaced base.

        One left behind names that base and so fails the next load. When it
        cannot be removed (a lock on Windows), an empty delta for *base_id*
        replaces it so later loads are not cold every run.
        """
        try:
            self._delta_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            empty = {"version": _DELTA_VERSION, "base_id": base_id, "added": {}, "removed": set()}
            with contextlib.suppress(Exception):
                dump_sealed_pickle(self._delta_path, empty, domain=_DELTA_FILENAME)

    def close(self) -> None:
        """Close the base file; the next read reopens it."""
        if self._base is not None:
            self._base.close()

    def release_memory(self) -> None:
        """Drop cached representations after a full scan has persisted them.

        Callers retain the kind lists they still need for collision
        verification, and the window tuples. The names of files too short to
        window are otherwise held for the whole scan.
        """
        self.close()
        self._base = None
        self._entries.clear()
        self._fresh.clear()

    # -- access ------------------------------------------------------------

    def get(self, content_hash: str) -> TokenEntry | None:
        entry = self.entry(content_hash)
        if entry is None:
            self.misses += 1
            return None
        self.hits += 1
        # Entries touched this run survive into the rewritten cache file.
        self._fresh[content_hash] = None
        return entry

    def entry(self, content_hash: str) -> TokenEntry | None:
        """Read an entry without touching hit/miss stats or freshness.

        The incremental pair-splice path reads unchanged files' cached
        tuples through this so its lookups don't skew the cache-hit
        telemetry that ``get`` feeds.
        """
        entry = self._entries.get(content_hash)
        if entry is not None or not self._in_base(content_hash):
            return entry
        entry = self._base.read(content_hash)
        if entry is None:
            return None
        _intern(entry[0])
        self._entries[content_hash] = entry
        return entry

    def survey(
        self, content_hashes: list[str], wanted: set[int]
    ) -> list[tuple[int, bool] | None]:
        """``(nloc, has a window hash in *wanted*)`` per key, ``None`` when unknown.

        Base entries are answered from the hash array alone.
        """
        stored = [k for k in content_hashes if k not in self._entries and self._in_base(k)]
        found = self._base.sharing(stored, wanted) if stored else {}
        for key in content_hashes:
            entry = self._entries.get(key)
            if entry is not None:
                hashes = map(itemgetter(0), entry[3])
                found[key] = (entry[2], not wanted.isdisjoint(hashes))
        return [found.get(key) for key in content_hashes]

    def retain(self, content_hash: str) -> bool:
        """Mark an entry as live so ``save`` keeps it.

        ``save`` rewrites the cache with only the entries touched this
        run; an incremental run that never reads unchanged files would
        otherwise evict them. Returns False when the hash is unknown.
        """
        if content_hash not in self._entries and not self._in_base(content_hash):
            return False
        self._fresh[content_hash] = None
        return True

    def put(
        self,
        content_hash: str,
        kinds: list[str],
        names: list[str],
        nloc: int,
        windows: list[tuple[int, int, int, int]],
    ) -> None:
        # Intern in place so the detector and cache share one kind list rather
        # than holding two repo-sized lists of references during a full scan.
        # Identity reuse also keeps the pickle compact and comparisons cheap.
        _intern(kinds)
        self._entries[content_hash] = (kinds, names, nloc, windows)
        self._fresh[content_hash] = None

    def _in_base(self, content_hash: str) -> bool:
        return (
            self._base is not None
            and content_hash in self._base.records
            and content_hash not in self._delta_shape[1]
        )


def _intern(kinds: list[str]) -> None:
    for index, kind in enumerate(kinds):
        kinds[index] = sys.intern(kind)
