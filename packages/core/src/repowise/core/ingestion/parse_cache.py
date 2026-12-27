"""Content-hash keyed cache for ParsedFile results.

Parsing is the repo-proportional term of every ingest: ``repowise update``
re-parses the whole repo when one file changed, and large-repo inits pay
minutes of tree-sitter time. A ParsedFile is a pure function of the file
*bytes* and the parser itself, so it caches safely keyed by
``(relative path, content hash)`` under a parser fingerprint (the compiled
``.scm`` query sources + ``PARSER_SCHEMA_VERSION``) that invalidates the whole
cache when extraction rules change. The fingerprint excludes the package
version on purpose so unrelated releases keep the cache warm.

Entries are stored as pickle *bytes* snapshotted at parse time — downstream
graph builds mutate ParsedFile in place (``Import.resolved_file``,
``NamedBinding.source_file`` are back-filled during resolution), so a hit
must deserialize a fresh object graph rather than share one. The path is
part of the key because symbol IDs embed it; a rename is a miss and
re-parses (producing IDs for the new path). On a hit the *current*
traversal ``FileInfo`` is rebound so git hash / mtime stay fresh.

Best-effort by design: any load/save/deserialize error degrades to a full
parse. The cache file is rewritten with only the entries touched this run,
so deleted files age out naturally.
"""

from __future__ import annotations

import dataclasses
import hashlib
import pickle
from functools import lru_cache
from pathlib import Path
from typing import Any

import structlog

from repowise.core.cache_seal import dump_sealed_pickle, load_sealed_pickle
from repowise.core.code_digest import code_digest

from . import models
from .models import FileInfo, ParsedFile

log = structlog.get_logger(__name__)

_CACHE_VERSION = 1
_CACHE_FILENAME = "parse_cache.pkl"

__all__ = ["ParseCache", "parser_fingerprint"]


def _models_schema_fingerprint(h: Any) -> None:
    """Fold the field shape of every cached dataclass into *h*.

    The cache pickles ``ParsedFile`` object graphs, so the fields of
    ``ParsedFile`` *and* every dataclass it nests (``Symbol``, ``Import``,
    ``CallSite``, ``FileInfo``, …) are part of the on-disk contract. When the
    code adds, removes, or retypes a field, an entry pickled by the old build
    deserializes into an object that is missing the attribute, and the next
    consumer that reads it crashes (``AttributeError: 'ParsedFile' object has
    no attribute '<new field>'``).

    Hashing the field set of every dataclass declared in :mod:`.models` makes
    such a change invalidate the cache automatically, without anyone having to
    remember to bump ``PARSER_SCHEMA_VERSION`` for a pure data-shape change.
    Iterating in name order keeps the digest stable across runs.
    """
    for name in sorted(vars(models)):
        obj = getattr(models, name)
        if not (isinstance(obj, type) and dataclasses.is_dataclass(obj)):
            continue
        if getattr(obj, "__module__", None) != models.__name__:
            continue  # skip re-exports; only fingerprint models.py's own types
        # A record with slots cannot be read from the pickle of one without.
        h.update(f"dc:{name}:{'__slots__' in vars(obj)}".encode())
        for f in dataclasses.fields(obj):
            # ``str(f.type)`` is the annotation text (string under
            # ``from __future__ import annotations``); it changes whenever a
            # field's declared type changes.
            h.update(f"|{f.name}:{f.type!s}".encode())


@lru_cache(maxsize=1)
def parser_fingerprint() -> str:
    """Fingerprint of everything that determines a ParsedFile besides bytes.

    Hashes every ``.scm`` query source (extraction rules), the lowering of the
    type engine's facts, the field shape of every cached dataclass in :mod:`.models` (so a ``ParsedFile`` schema change
    self-invalidates), plus ``PARSER_SCHEMA_VERSION`` (Python-side extraction
    logic). Deliberately *not* the package ``__version__``: an unrelated release
    must not churn a user's whole parse cache. The schema version is bumped only
    when parser / extractor *behaviour* changes (same fields, different values),
    so a mismatch still invalidates the cache when correctness demands it. See
    :mod:`repowise.core.upgrade.version`.
    """
    h = hashlib.sha256()
    h.update(f"cache-version:{_CACHE_VERSION}".encode())
    try:
        from repowise.core.upgrade.version import PARSER_SCHEMA_VERSION

        h.update(f"parser-schema:{PARSER_SCHEMA_VERSION}".encode())
    except Exception:
        h.update(b"parser-schema:unknown")
    try:
        _models_schema_fingerprint(h)
    except Exception:
        h.update(b"models-schema:unreadable")
    try:
        from .parser.grammars import parser_dependency_versions

        h.update(f"grammars:{parser_dependency_versions()}".encode())
    except Exception:
        h.update(b"grammars:unreadable")
    here = Path(__file__).parent
    try:
        for source in sorted((here / "queries").glob("*.scm")):
            h.update(source.name.encode())
            h.update(source.read_bytes())
    except Exception:
        h.update(b"queries:unreadable")
    # The lowerings, the shapes they fill and their limits change what a parse stores.
    try:
        h.update(
            code_digest(
                "ingestion/parser/flow",
                "ingestion/type_engine/facts.py",
                "ingestion/type_engine/limits.py",
            ).encode()
        )
    except Exception:
        h.update(b"lowering:unreadable")
    return h.hexdigest()


class ParseCache:
    """Pickle-backed ``(path, content_hash) -> ParsedFile-bytes`` store."""

    def __init__(self, cache_dir: Path | str) -> None:
        self._path = Path(cache_dir) / _CACHE_FILENAME
        self._fingerprint = parser_fingerprint()
        self._entries: dict[tuple[str, str], bytes] = {}
        self._fresh: dict[tuple[str, str], bytes] = {}
        # Parses made without their grammar: never served as hits (the grammar
        # may load next run), but kept so the next run knows the file and
        # can tell an unchanged one from an edit.
        self._unparsed: dict[tuple[str, str], bytes] = {}
        self._fresh_unparsed: dict[tuple[str, str], bytes] = {}
        self._by_path: dict[str, list[tuple[str, str]]] | None = None
        self._loaded_paths: set[str] = set()
        # Files whose parse also reads the repo's macro facts, and their digest.
        self._facts_paths: frozenset[str] = frozenset()
        self._facts_digest = ""
        self.hits = 0
        self.misses = 0

    def key_on_macro_facts(self, paths: frozenset[str], digest: str) -> None:
        """Key *paths* on the macro facts *digest* too: their parse picks a ``#define`` arm."""
        self._facts_paths, self._facts_digest = paths, digest

    def keyed_on_facts_before(self, path: str, content_hash: str) -> bool:
        """Whether the last run parsed these bytes of *path* under some macro facts.

        A file that left :meth:`key_on_macro_facts` (the database is gone) re-parses
        on its plain key; this says its ``#define`` arm may have moved.
        """
        prefix = f"{content_hash}|macro:"
        return any(key[1].startswith(prefix) for key in self._paths_index().get(path, ()))

    def _paths_index(self) -> dict[str, list[tuple[str, str]]]:
        if self._by_path is None:
            self._by_path = {}
            for key in (*self._entries, *self._unparsed):
                self._by_path.setdefault(key[0], []).append(key)
        return self._by_path

    def _key(self, path: str, content_hash: str) -> tuple[str, str]:
        if path in self._facts_paths:
            return (path, f"{content_hash}|macro:{self._facts_digest}")
        return (path, content_hash)

    # -- lifecycle ---------------------------------------------------------

    def load(self) -> None:
        try:
            # HMAC-verify *before* unpickling — the cache lives inside the
            # indexed repo and is attacker-writable (see cache_seal).
            payload = load_sealed_pickle(self._path, domain=_CACHE_FILENAME)
            if (
                payload.get("version") != _CACHE_VERSION
                or payload.get("fingerprint") != self._fingerprint
            ):
                return
            self._entries = payload.get("files", {})
            self._unparsed = payload.get("unparsed", {})
            self._loaded_paths = {path for path, _hash in (*self._entries, *self._unparsed)}
        except FileNotFoundError:
            return
        except Exception as exc:  # corrupt / unreadable / unsigned -> full parse
            log.debug("parse_cache_load_failed", error=str(exc))

    def save(self) -> None:
        """Atomically persist the entries used or created this run."""
        try:
            payload = {
                "version": _CACHE_VERSION,
                "fingerprint": self._fingerprint,
                "files": self._fresh,
                "unparsed": self._fresh_unparsed,
            }
            dump_sealed_pickle(self._path, payload, domain=_CACHE_FILENAME)
        except Exception as exc:
            log.debug("parse_cache_save_failed", error=str(exc))

    # -- access ------------------------------------------------------------

    def get(self, file_info: FileInfo, content_hash: str) -> ParsedFile | None:
        """Return a fresh ParsedFile for *content_hash* or None on miss.

        Hits deserialize a new object graph (downstream resolution mutates
        ParsedFile in place) and rebind the current *file_info* so traversal
        metadata (git hash, mtime) stays current. *content_hash* is the
        caller's source fingerprint, including extractor identity/version
        when the file is plugin-extracted.
        """
        key = self._key(file_info.path, content_hash)
        blob = self._entries.get(key)
        if blob is None:
            self.misses += 1
            return None
        try:
            # An entry of the cache file load_sealed_pickle verified on load.
            parsed: Any = pickle.loads(blob)  # repowise-security-ignore: pickle_loads
        except Exception as exc:  # corrupt entry -> re-parse this file
            log.debug("parse_cache_entry_corrupt", path=file_info.path, error=str(exc))
            self.misses += 1
            return None
        if parsed.file_info.language != file_info.language:
            # Read as another language (a ``.h`` by its content): not this parse.
            self.misses += 1
            return None
        self.hits += 1
        self._fresh[key] = blob
        parsed.file_info = file_info
        # Pickles written before ParsedFile carried content_hash deserialize
        # with the field empty; the cache key already proves the bytes match.
        parsed.content_hash = content_hash
        return parsed

    def known_paths(self) -> set[str]:
        """Paths of every entry loaded from disk: what the last run parsed."""
        return set(self._loaded_paths)

    def previous_entry(self, path: str, *, exclude_hash: str) -> ParsedFile | None:
        """The one earlier parse of *path* whose content hash is not *exclude_hash*.

        A changed file misses on its new hash, but the entry the last run wrote
        is still loaded, which gives an exact before/after of the same file.
        ``None`` when there is no such entry or it is ambiguous (several old
        versions), so a caller never compares against the wrong one.
        """
        current = self._key(path, exclude_hash)
        keys = [key for key in self._paths_index().get(path, ()) if key != current]
        if len(keys) != 1:
            return None
        try:
            # An entry of the cache file load_sealed_pickle verified on load.
            blob = self._entries[keys[0]] if keys[0] in self._entries else self._unparsed[keys[0]]
            parsed: Any = pickle.loads(blob)  # repowise-security-ignore: pickle_loads
        except Exception as exc:
            log.debug("parse_cache_entry_corrupt", path=path, error=str(exc))
            return None
        return parsed

    def was_unparsed(self, path: str, content_hash: str) -> bool:
        """Whether the last run also parsed these exact bytes without their grammar.

        Such a file re-parses every run in case its grammar has loaded; when it
        has not, the fresh parse is the one the last run made.
        """
        return self._key(path, content_hash) in self._unparsed

    def put(self, parsed: ParsedFile, content_hash: str) -> None:
        """Snapshot *parsed* (call before any graph build mutates it)."""
        try:
            blob = pickle.dumps(parsed, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception as exc:
            log.debug("parse_cache_put_failed", path=parsed.file_info.path, error=str(exc))
            return
        key = self._key(parsed.file_info.path, content_hash)
        if parsed.grammar_missing:
            # Not a hit next run, when the grammar may have loaded.
            self._fresh_unparsed[key] = blob
            return
        self._entries[key] = blob
        self._fresh[key] = blob
