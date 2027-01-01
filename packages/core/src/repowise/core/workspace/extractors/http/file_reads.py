"""Each file's routes and client calls, kept between two reads of one repository.

What a file yields depends on more than its text: a prefix another file mounts
it under, a client instance it imports, a base class the index places
elsewhere, a ``go.mod``. So a fact here is the rows *and* every question their
extraction asked outside the file, with the answers. It is used again only for
the same text and the same answers, a "no such file" or "no such key" included.
A changed prefix, a moved symbol or a new config file therefore re-reads the
files that asked about it, and those only.

The questions are heard because a dialect reaches outside its file through its
:class:`..base.ScanContext` alone: ``mounts``, ``index``, ``imports`` and ``repo_root`` are
handed over as listening stand-ins. One that asks something a stand-in cannot
answer for later (a directory listing) is read with the real objects and never
kept.

Rows are kept as the dialects return them, before a service is assigned or an
OpenAPI document merged, so neither can go stale here.
"""

from __future__ import annotations

import copy
import io
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from repowise.core.file_facts import FileFacts, fact_fingerprint, text_digest

if TYPE_CHECKING:
    from collections.abc import Sequence

    from repowise.core.analysis.import_drift import Resolve
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex

    from ..base import ScanContext

T = TypeVar("T")
#: Which mounts a listing of the map is compared over.
Listing = Literal["routes", "all"]

ROUTE_READS_FILENAME = "route_reads.pkl"
CALL_READS_FILENAME = "call_reads.pkl"
MAP_ROUTE_READS_FILENAME = "map_route_reads.pkl"
MAP_CALL_READS_FILENAME = "map_call_reads.pkl"
#: The code a dialect's answer runs through (``test_file_reads`` checks it against
#: the imports). What the index stores is compared as an answer, so the parser is not here.
ROUTE_SOURCES = (
    "workspace/extractors",
    "workspace/contracts.py",
    "workspace/origins.py",
    "workspace/repo_index.py",
    "ingestion/framework_routes.py",
    "ingestion/framework_routes_args.py",
    "ingestion/framework_routes_chi.py",
    "ingestion/framework_routes_fastify.py",
    "ingestion/framework_routes_go.py",
    "ingestion/framework_routes_gorilla.py",
    "ingestion/framework_routes_hapi.py",
    "ingestion/framework_routes_js.py",
    "ingestion/framework_routes_koa.py",
    "ingestion/framework_routes_next_pages.py",
    "ingestion/commonjs_exports.py",
    "ingestion/languages",
    "ingestion/parser/grammars.py",
    "ingestion/python_local_refs.py",
    "ingestion/resolvers/go.py",
    "ingestion/source_mask.py",
    "analysis/security/masking.py",
    "code_origin.py",
    "config_text.py",
    "copied_code.py",
    "file_facts.py",
    "pyparse.py",
    "rust_test_code.py",
    "support_paths.py",
    "symbol_spans.py",
    "test_paths.py",
)


@dataclass
class _Asked:
    """The questions one file's extraction asked, and what it was told."""

    #: Whether there was a symbol table to ask. Without one no question is heard.
    #: None where the reader is never handed one, as when mounts are collected.
    indexed: bool | None
    #: ``key -> value``; None for a key nothing declares.
    mounts: dict[str, str | None] = field(default_factory=dict)
    #: The digest of the whole map, when it was listed.
    every_mount: bytes | None = None
    #: ``(accessor, argument) -> digest`` of the symbols returned.
    symbols: dict[tuple[str, str], bytes] = field(default_factory=dict)
    #: ``(question, path) -> answer``: is it a file, and the digest of its bytes.
    disk: dict[tuple[str, str], bool | bytes | None] = field(default_factory=dict)
    #: ``(importing file, specifier) -> file`` of each JS, TS or Rust import followed.
    imports: dict[tuple[str, str], str | None] = field(default_factory=dict)
    #: Something was asked that cannot be asked again.
    lost: bool = False


@dataclass
class FileRead:
    """What one file gave a read, and what it rests on."""

    mounts: list[dict[str, str]]
    rows: Any = None
    #: Asked while collecting ``mounts``, before the map of them stands.
    asked_for_mounts: _Asked = field(default_factory=lambda: _Asked(None))
    #: Lost until ``rows`` are read: an extraction that raises first leaves none to use again.
    asked: _Asked = field(default_factory=lambda: _Asked(False, lost=True))


class _Mounts(Mapping[str, str]):
    """The mount map, noting each key looked up."""

    def __init__(self, world: World, asked: _Asked, listed: Listing) -> None:
        self._world, self._asked, self._listed = world, asked, listed

    def __getitem__(self, key: str) -> str:
        key = sys.intern(key)  # one spelling in the store, however many files ask
        value = self._world.mounts.get(key)
        # A listing of the whole map already answers for each key.
        if self._asked.every_mount is None or self._listed != "all":
            self._asked.mounts[key] = value
        if value is None:
            raise KeyError(key)
        return value

    def __iter__(self) -> Iterator[str]:
        self._asked.every_mount = self._world.every_mount(self._listed)
        return iter(self._world.mounts)

    def __len__(self) -> int:
        self._asked.every_mount = self._world.every_mount(self._listed)
        return len(self._world.mounts)


class _Index:
    """The symbol table, noting each lookup."""

    def __init__(self, world: World, asked: _Asked) -> None:
        self._world, self._asked = world, asked

    @property
    def repo_path(self) -> _Path:
        return _Path(self._world, self._asked)

    def symbols_for_file(self, rel_path: str) -> Sequence[IndexedSymbol]:
        return self._symbols("symbols_for_file", rel_path)

    def symbols_named(self, name: str) -> Sequence[IndexedSymbol]:
        return self._symbols("symbols_named", name)

    def _symbols(self, accessor: str, argument: str) -> Sequence[IndexedSymbol]:
        self._asked.symbols[accessor, argument] = self._world.symbols(accessor, argument)
        return getattr(self._world.index, accessor)(argument)

    def __getattr__(self, name: str) -> Any:
        self._asked.lost = True
        return getattr(self._world.index, name)


class _Path:
    """A path below the repository, noting what is asked of the disk."""

    def __init__(self, world: World, asked: _Asked, rel: PurePosixPath | None = None) -> None:
        self._world, self._asked = world, asked
        self._rel = PurePosixPath() if rel is None else rel

    def __truediv__(self, other: Any) -> _Path:
        rel = self._rel / str(other).replace(os.sep, "/")  # elsewhere a backslash is a name's
        if rel.is_absolute() or Path(str(other)).is_absolute():
            self._asked.lost = True
        return _Path(self._world, self._asked, rel)

    def is_file(self) -> bool:
        rel = str(self._rel)
        answer = self._asked.disk["is_file", rel] = self._world.disk("is_file", rel)
        return bool(answer)

    def read_text(self, encoding: str | None = None, errors: str | None = None) -> str:
        # The answer is noted from the bytes handed over, so a write in between
        # cannot leave one version's digest beside another's rows.
        key = ("bytes", str(self._rel))
        try:
            raw = self._real().read_bytes()
        except OSError:
            self._note(key, None)
            raise
        self._note(key, text_digest(raw))
        return io.TextIOWrapper(io.BytesIO(raw), encoding=encoding, errors=errors).read()

    def _note(self, key: tuple[str, str], answer: bytes | None) -> None:
        # Written between two reads: the rows rest on both versions, so none can stand for them.
        if self._asked.disk.setdefault(key, answer) != answer:
            self._asked.lost = True

    def _real(self) -> Path:
        return self._world.root / self._rel

    def __fspath__(self) -> str:
        self._asked.lost = True
        return str(self._real())

    __str__ = __fspath__

    def __getattr__(self, name: str) -> Any:
        self._asked.lost = True
        return getattr(self._real(), name)


def _is_variant(other: str, plain: str) -> bool:
    """Whether *other* is *plain* for one platform: ``api.native.js`` of ``api.js``."""
    return other.startswith(plain.rpartition(".")[0] + ".")


class World:
    """What a file's extraction can ask about, each question answered once per read."""

    def __init__(
        self, root: Path, index: RepoIndex | None, resolver: Callable[[], Resolve] | None = None
    ) -> None:
        self.root = root
        self.index = index
        #: Builds the import resolver, or gives the one already built.
        self._resolver = resolver
        self._imports: dict[tuple[str, str], str | None] = {}
        self.mounts: Mapping[str, str] = {}
        #: The mounts route dialects declare. A client dialect's keys never
        #: change a route, so a listing is compared without them.
        self.route_mounts: Mapping[str, str] = {}
        self._every_mount: dict[Listing, bytes] = {}
        self._symbols: dict[tuple[str, str], bytes] = {}
        self._disk: dict[tuple[str, str], bool | bytes | None] = {}

    def set_mounts(self, mounts: Mapping[str, str], route_mounts: Mapping[str, str]) -> None:
        self.mounts, self.route_mounts = mounts, route_mounts
        self._every_mount.clear()

    def every_mount(self, listed: Listing) -> bytes:
        if listed not in self._every_mount:
            keys = self.route_mounts if listed == "routes" else self.mounts
            # As the whole map has them, in its order: a dialect may take the first
            # match, and a key a client dialect gives another value is dropped.
            entries = [(key, value) for key, value in self.mounts.items() if key in keys]
            self._every_mount[listed] = text_digest(repr(entries))
        return self._every_mount[listed]

    def symbols(self, accessor: str, argument: str) -> bytes:
        key = (accessor, argument)
        if key not in self._symbols:
            found = getattr(self.index, accessor)(argument) if self.index is not None else None
            self._symbols[key] = text_digest(repr(None if found is None else list(found)))
        return self._symbols[key]

    def disk(self, question: str, rel: str) -> bool | bytes | None:
        key = (question, rel)
        if key not in self._disk:
            path = self.root / rel
            if question == "is_file":
                self._disk[key] = path.is_file()
            else:
                try:
                    self._disk[key] = text_digest(path.read_bytes())
                except OSError:
                    self._disk[key] = None
        return self._disk[key]

    def _disk_says(self, question: str, rel: str) -> bool | bytes | None:
        """:meth:`disk`, None for a folder that cannot be entered now: read the file again."""
        try:
            return self.disk(question, rel)
        except OSError:
            return None

    def imported_file(self, rel_path: str, spec: str) -> str | None:
        """The repo file that *spec* names in *rel_path*, resolved as the graph build does."""
        key = (rel_path, spec)
        if key not in self._imports:
            self._imports[key] = self._resolve(rel_path, spec)
        return self._imports[key]

    def _resolve(self, rel_path: str, spec: str) -> str | None:
        from repowise.core.ingestion.models import Import

        if self._resolver is None:
            return None
        imp = Import("", spec, [], spec.startswith("."), None)
        language = "rust" if rel_path.endswith(".rs") else "typescript"
        try:  # JS and TS imports resolve alike
            found = self._resolver()(imp, rel_path, language)
        except Exception:  # a config the resolver cannot read leaves the import unread
            return None
        # A package has a target too, ``external:react``. Of one file per platform
        # (``api.js``, ``api.native.js``) the plain one answers, and without it none does.
        files = [f for f in found if not f.startswith("external:")]
        return next((f for f in files if all(o == f or _is_variant(o, f) for o in files)), None)

    def listening(self, ctx: ScanContext, asked: _Asked, listed: Listing) -> ScanContext:
        """*ctx* with each way out of its file noted in *asked*."""

        def imported_file(rel_path: str, spec: str) -> str | None:
            found = asked.imports[rel_path, spec] = self.imported_file(rel_path, spec)
            return found

        heard = replace(
            ctx,
            mounts=_Mounts(self, asked, listed),
            index=None if ctx.index is None else _Index(self, asked),  # type: ignore[arg-type]
            repo_root=_Path(self, asked),  # type: ignore[arg-type]
            imports=imported_file,
        )
        # One file, one set of gates and masks, whichever context asks for them.
        object.__setattr__(heard, "_memo", ctx._memo)
        return heard

    def still_says(self, asked: _Asked, listed: Listing) -> bool:
        """Whether every question in *asked* gets the same answer now."""
        return (
            not asked.lost
            and asked.indexed in (None, self.index is not None)
            and all(self._disk_says(*key) == was for key, was in asked.disk.items())
            and all(self.mounts.get(key) == was for key, was in asked.mounts.items())
            and all(self.imported_file(*key) == was for key, was in asked.imports.items())
            and all(self.symbols(*key) == was for key, was in asked.symbols.items())
            and (asked.every_mount is None or asked.every_mount == self.every_mount(listed))
        )


@lru_cache(maxsize=1)
def _fingerprint() -> str | None:
    from repowise.core.ingestion.parser.grammars import _get_language, parser_dependency_versions

    sources = fact_fingerprint(*ROUTE_SOURCES)
    # Imported constants are read from the syntax tree: a grammar release changes them,
    # and a grammar that does not load leaves them unread until it is repaired.
    missing = [tag for tag in ("typescript", "tsx") if _get_language(tag) is None]
    versions = parser_dependency_versions()
    return None if sources is None else f"{versions}|without {missing}|{sources}"


def _usable(cache_dir: Path) -> bool:
    try:
        return cache_dir.is_dir()
    except OSError:  # below a folder this user may not enter
        return False


class FileReads(FileFacts[FileRead]):
    """``(alias, path, digest of the text) -> rows``, kept in a repository's ``.repowise``.

    *reuse* false starts empty: a full read, for the next one to reuse.
    """

    filename: str
    #: Which mounts a listing is compared over (:attr:`World.route_mounts`).
    listed: Listing

    def __init__(
        self, cache_dir: Path, *, reuse: bool = True, lender: FileReads | None = None
    ) -> None:
        self._reuse = reuse
        #: Another reader of the same files, asked for a file's mounts before they are collected.
        self._lender = lender
        #: Files answered from the store, and files read.
        self.reused = self.read = 0
        super().__init__(cache_dir if _usable(cache_dir) else None, self.filename, _fingerprint())

    def _load(self, path: Path) -> None:
        if self._reuse:
            super()._load(path)

    def held(self, ctx: ScanContext) -> FileRead | None:
        """What this run or the last one read of *ctx*'s file, its answers not checked."""
        key = _key(ctx)
        return self._fresh.get(key) or self._stored.get(key)

    def mounts(
        self, ctx: ScanContext, world: World, collect: Callable[[ScanContext], list[dict[str, str]]]
    ) -> list[dict[str, str]]:
        """What *ctx*'s file mounts, kept or read by *collect*."""
        key = _key(ctx)
        kept = self._stored.get(key)
        if kept is not None and world.still_says(kept.asked_for_mounts, self.listed):
            if self._lender is not None and self._lender.held(ctx) is None:
                self._lender._fresh[key] = FileRead(
                    kept.mounts, asked_for_mounts=kept.asked_for_mounts
                )
            return kept.mounts
        lent = self._borrowed(ctx, world, collect)
        if lent is not None:
            self._stored.pop(key, None)
            self._fresh[key] = FileRead(lent.mounts, asked_for_mounts=lent.asked_for_mounts)
            return lent.mounts
        asked = _Asked(None)
        found = collect(world.listening(ctx, asked, self.listed))
        if asked.lost:
            found = collect(ctx)
        asked.lost = asked.lost or ctx.failed  # as in :meth:`rows`
        self._stored.pop(key, None)
        self._fresh[key] = FileRead(found, asked_for_mounts=asked)
        return found

    def _borrowed(
        self, ctx: ScanContext, world: World, collect: Callable[[ScanContext], list[dict[str, str]]]
    ) -> FileRead | None:
        """The lender's read of *ctx*'s file, its mounts good for *world*.

        A file the lender has not seen is added to it, without rows; nothing there is replaced.
        """
        if self._lender is None:
            return None
        held = self._lender.held(ctx)
        if held is None:
            self._lender.mounts(ctx, world, collect)
            return self._lender.held(ctx)
        return held if world.still_says(held.asked_for_mounts, self.listed) else None

    def rows(self, ctx: ScanContext, world: World, extract: Callable[[ScanContext], T]) -> T:
        """*ctx*'s rows, kept or read by *extract*; the caller may change them."""
        key = _key(ctx)
        kept = self._stored.get(key)
        if kept is not None and world.still_says(kept.asked, self.listed):
            self.reused += 1
            self._fresh[key] = kept
            return copy.deepcopy(kept.rows)
        self.read += 1
        asked = _Asked(world.index is not None)
        found = extract(world.listening(ctx, asked, self.listed))
        if asked.lost:
            found = extract(ctx)
        # A failure may pass (no memory, a locked file): read again next time.
        asked.lost = asked.lost or ctx.failed
        entry = kept if kept is not None else self._fresh[key]
        self._fresh[key] = replace(entry, rows=copy.deepcopy(found), asked=asked)
        return found


class RouteReads(FileReads):
    """The routes, written by the route table's read."""

    filename = ROUTE_READS_FILENAME
    listed = "routes"


class CallReads(FileReads):
    """The client calls, written by the contracts' own read."""

    filename = CALL_READS_FILENAME
    listed = "all"


class MapRouteReads(RouteReads):
    """The routes as the overview's system map reads them: over fewer files, with no index."""

    filename = MAP_ROUTE_READS_FILENAME


class MapCallReads(CallReads):
    """The client calls of the same read."""

    filename = MAP_CALL_READS_FILENAME


def _key(ctx: ScanContext) -> tuple[str, str, str, bytes]:
    # The alias stands in every row, and a checkout can be moved or copied with its store.
    # A component is read as ``.ts`` by one reader and as itself by another.
    return ctx.repo_alias, ctx.rel_path, ctx.suffix, text_digest(ctx.content)


__all__ = [
    "CALL_READS_FILENAME",
    "MAP_CALL_READS_FILENAME",
    "MAP_ROUTE_READS_FILENAME",
    "ROUTE_READS_FILENAME",
    "ROUTE_SOURCES",
    "CallReads",
    "FileRead",
    "FileReads",
    "MapCallReads",
    "MapRouteReads",
    "RouteReads",
    "World",
]
