"""Read-only index access for the cross-repo hooks.

The hooks run immediately after ingestion writes each repo's
``.repowise/wiki.db`` and, until now, re-derived from raw text what that
database already holds. This is the read side: one connection per repo, opened
once and held across every hook phase.

Read-only in intent, not in mechanism — the shared :func:`.registry.open_repo_db`
runs the same schema check the MCP read path does.

Line ranges here are the *index's*, so a file edited after its repo was
indexed can hand back a span that no longer describes the bytes on disk. A
caller slicing source with these numbers must bound them against the content
it holds — see :func:`.extractors.from_index.symbols_for_content`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from repowise.core.ingestion.external_calls import CALL_KINDS
from repowise.core.symbol_spans import symbol_at

if TYPE_CHECKING:
    from collections.abc import (
        Awaitable,
        Callable,
        Collection,
        Coroutine,
        Iterable,
        Mapping,
        Sequence,
    )

    from sqlalchemy.ext.asyncio import AsyncSession

    from repowise.core.build_units.model import BuildUnit
    from repowise.core.build_units.services import RepoServices
    from repowise.core.entries.by_service import ServiceStarts
    from repowise.core.ingestion.external_calls import ExternalCallSite
    from repowise.core.workspace.contracts import Contract

_log = logging.getLogger("repowise.workspace.repo_index")

_T = TypeVar("_T")

# Node-id prefix ingestion gives an import target it could not resolve inside
# the repo — a third-party package or a sibling workspace repo.
EXTERNAL_PREFIX = "external:"

# How far below a declaration line its symbol may open. Covers a stack of
# decorators or annotations and the blank lines between them. The ceiling: a
# declaration this close above an unrelated *nested* definition binds to it,
# since the index alone cannot tell a decorator run from ordinary code. Reading
# the intervening text would settle it, at the cost of the caller holding the
# file (see :func:`.extractors.from_index._decorators_above`, which does).
_DECLARATION_LOOKAHEAD = 8


@dataclass(frozen=True, slots=True)
class IndexedSymbol:
    """One ``wiki_symbols`` row: what ingestion parsed, without the body."""

    symbol_id: str  # "<rel_path>::<name>", the ingestion Symbol.id
    name: str
    qualified_name: str
    kind: str
    signature: str
    file_path: str
    start_line: int  # 1-indexed, inclusive
    end_line: int  # 1-indexed, inclusive
    visibility: str
    #: ingestion's language key. Defaults so a caller building one by hand
    #: (the tests, and from_index) need not know about it.
    language: str = ""


@dataclass(frozen=True)
class ExternalImport:
    """An ``imports`` edge from a repo file to an unresolved external target."""

    source_file: str
    external_name: str  # the target with its ``external:`` prefix stripped
    imported_names: tuple[str, ...]


@dataclass(frozen=True)
class StoredSymbols:
    """The symbols one :class:`RepoIndex` read, for the next one to take over."""

    repo_id: str
    #: Their number, newest write and line sums; a reader with another stamp reads again.
    stamp: tuple[Any, ...]
    by_file: dict[str, list[IndexedSymbol]]
    by_name: dict[str, list[IndexedSymbol]]


#: What separates a qualifier from the name it qualifies, across the languages
#: whose handler expressions reach :meth:`RepoIndex.symbol_named`.
_QUALIFIER_RE = re.compile(r"::|\.")


class RepoIndex:
    """Read-only accessor over one repo's ``wiki.db``.

    Built by :func:`open_workspace_index`, or by :meth:`from_symbols` from rows
    the caller already holds; the caller owns :meth:`close`. Every accessor is a
    pure in-memory read of what was loaded, so a dialect may call one from the
    worker thread it runs in.
    """

    def __init__(
        self,
        alias: str,
        repo_path: Path,
        session: AsyncSession | Any,
        engine: Any,
        *,
        # Required: an empty id makes every repository-scoped query return nothing.
        repo_id: str,
    ) -> None:
        self.alias = alias
        self.repo_path = repo_path
        self.repo_id = repo_id
        self._session = session
        self._engine = engine
        self._by_file: dict[str, list[IndexedSymbol]] = {}
        self._by_name: dict[str, list[IndexedSymbol]] = {}
        self._externals: list[ExternalImport] = []
        self._origins: Mapping[str, str] | None = None
        self._graph: Any = None
        self._symbols_stamp: tuple[Any, ...] | None = None
        self._calls: list[ExternalCallSite] = []
        #: Whether :meth:`java_calls` holds every call of the repo that ingestion records.
        self.calls_complete = False

    @classmethod
    def from_symbols(
        cls,
        alias: str,
        symbols: Iterable[IndexedSymbol],
        *,
        repo_id: str,
        session: Any = None,
        names: Mapping[str, Sequence[IndexedSymbol]] | None = None,
        origins: Mapping[str, str] | None = None,
        externals: Iterable[ExternalImport] = (),
        graph: Any = None,
    ) -> RepoIndex:
        """An index over *symbols* the caller already holds, with no database.

        *session* is whatever the caller's test-impact reads take (see
        :func:`.test_impact.analyze_workspace_test_impact`); :meth:`close` leaves
        it alone. *names* replaces the name lookup built from *symbols*, for a
        caller that loads only some files but resolves names across the repo.
        *origins* maps a path to its stored ``code_origin``, for a caller whose
        *session* cannot read the health rows; contract extraction judges an
        end's origin by it in place of the session (see :attr:`origins`).
        *externals* are the ``imports`` edges leaving the repo
        (:meth:`external_import_edges`). *graph* is the repo's whole built graph,
        for a caller whose graph is not stored yet. It wins over *session* where
        both are given, and needs *origins*: without them a test's calls count as
        production ones.
        """
        index = cls(alias, Path(), session, None, repo_id=repo_id)
        index._index(symbols)
        if names is not None:
            index._by_name = names  # type: ignore[assignment]
        if origins is not None:
            index._origins = origins
        index._externals = list(externals)
        index._graph = graph
        return index

    # -- Loading -----------------------------------------------------------

    def _index(self, symbols: Iterable[IndexedSymbol]) -> None:
        for sym in symbols:
            self._by_file.setdefault(sym.file_path, []).append(sym)
        # Outermost first, so the first span containing a line is the class and
        # the last is the method.
        for file_symbols in self._by_file.values():
            file_symbols.sort(key=lambda s: (s.start_line, -s.end_line))
            for sym in file_symbols:
                self._by_name.setdefault(sym.name, []).append(sym)

    async def _load(self, repo_id: str, held: StoredSymbols | None = None) -> None:
        """Read the repo's rows; its symbols from *held* while the store still has those."""
        from sqlalchemy import func, select

        from repowise.core.persistence.models import WikiSymbol

        stamp = await self._session.execute(
            select(
                func.count(),
                func.max(WikiSymbol.updated_at),
                # A server corrects lines without the update lock, and its clock may run behind.
                func.sum(WikiSymbol.start_line),
                func.sum(WikiSymbol.end_line),
            ).where(WikiSymbol.repository_id == repo_id)
        )
        # Taken before the rows: a write in between makes the next stamp differ.
        self._symbols_stamp = tuple(stamp.one())
        if held is not None and (held.repo_id, held.stamp) == (repo_id, self._symbols_stamp):
            self._by_file, self._by_name = held.by_file, held.by_name
        else:
            await self._load_symbols(repo_id)
        await self._load_externals(repo_id)

    async def _load_symbols(self, repo_id: str) -> None:
        from sqlalchemy import select

        from repowise.core.persistence.models import WikiSymbol

        rows = await self._session.execute(
            select(
                WikiSymbol.symbol_id,
                WikiSymbol.name,
                WikiSymbol.qualified_name,
                WikiSymbol.kind,
                WikiSymbol.signature,
                WikiSymbol.file_path,
                WikiSymbol.start_line,
                WikiSymbol.end_line,
                WikiSymbol.visibility,
                WikiSymbol.language,
            ).where(WikiSymbol.repository_id == repo_id)
        )
        # By keyword: eight of the ten fields are strings, so a reordered or
        # inserted column would swap values positionally without error.
        self._index(
            IndexedSymbol(
                symbol_id=row.symbol_id,
                name=row.name,
                qualified_name=row.qualified_name,
                kind=row.kind,
                signature=row.signature,
                file_path=row.file_path,
                start_line=row.start_line,
                end_line=row.end_line,
                visibility=row.visibility,
                language=row.language or "",
            )
            for row in rows
        )

    async def _load_externals(self, repo_id: str) -> None:
        from sqlalchemy import select

        from repowise.core.persistence.models import GraphEdge

        edges = await self._session.execute(
            select(
                GraphEdge.source_node_id,
                GraphEdge.target_node_id,
                GraphEdge.imported_names_json,
            ).where(
                GraphEdge.repository_id == repo_id,
                GraphEdge.edge_type == "imports",
                GraphEdge.target_node_id.startswith(EXTERNAL_PREFIX),
            )
        )
        for source, target, names_json in edges:
            try:
                names = json.loads(names_json or "[]")
            except ValueError:
                names = []
            if not isinstance(names, list):
                names = []
            self._externals.append(
                ExternalImport(
                    source_file=source,
                    external_name=target[len(EXTERNAL_PREFIX) :],
                    imported_names=tuple(n for n in names if isinstance(n, str)),
                )
            )

    async def load_java_calls(self) -> None:
        """Read a Java repo's stored calls into packages, where the index holds every one."""
        from repowise.core.persistence import crud

        # Rows without the current stamp can be those of an older build.
        if any(
            f.endswith(".java") for f in self._by_file
        ) and await crud.external_call_sites_complete(self._session, self.repo_id):
            self._calls = await crud.list_external_call_sites(
                self._session, self.repo_id, kinds=CALL_KINDS
            )
            self.calls_complete = True

    # -- Public API --------------------------------------------------------

    def stored_symbols(self) -> StoredSymbols | None:
        """What this index read, for :func:`open_repo_index`; ``None`` without a store."""
        if self._symbols_stamp is None:
            return None
        return StoredSymbols(self.repo_id, self._symbols_stamp, self._by_file, self._by_name)

    def fingerprint(self) -> str:
        """Equal for two indexes with the same symbols and the same imports leaving the repo."""
        symbols = sorted(
            (
                s.symbol_id,
                s.name,
                s.qualified_name,
                s.kind,
                s.signature,
                s.start_line,
                s.end_line,
            )
            for held in self._by_file.values()
            for s in held
        )
        externals = sorted(
            (e.source_file, e.external_name, sorted(e.imported_names)) for e in self._externals
        )
        return hashlib.sha256(repr((symbols, externals)).encode()).hexdigest()

    @property
    def session(self) -> AsyncSession | Any:
        """The connection the index holds; reachability queries run on it too."""
        return self._session

    @property
    def origins(self) -> Mapping[str, str] | None:
        """Stored ``code_origin`` by path the caller handed in, or ``None`` (read the session)."""
        return self._origins

    @property
    def graph(self) -> Any:
        """The repo's built graph the caller handed in, or ``None`` (read the session)."""
        return self._graph

    def files(self) -> Collection[str]:
        """Every file with parsed symbols (POSIX, repo-relative)."""
        return self._by_file.keys()

    def symbols_for_file(self, rel_path: str) -> list[IndexedSymbol]:
        """Symbols declared in *rel_path* (POSIX, repo-relative), outermost first."""
        return self._by_file.get(rel_path, [])

    def symbols_named(self, name: str) -> Sequence[IndexedSymbol]:
        """Every symbol whose own (unqualified) name is *name*, across the repo."""
        return self._by_name.get(name, ())

    def symbol_at(self, rel_path: str, line: int) -> IndexedSymbol | None:
        """The innermost symbol whose span contains *line*, or None."""
        return symbol_at(self._by_file.get(rel_path, ()), line)

    def declared_symbol_at(self, rel_path: str, line: int) -> IndexedSymbol | None:
        """The symbol a declaration on *line* names, or None.

        :meth:`symbol_at` answers "which symbol contains this line", which is
        the wrong question for a declaration that sits *above* its handler: a
        route decorator or annotation is outside the handler's span, because
        the parser takes a symbol's span from the definition node rather than
        the decorated one. So a symbol opening just below *line* is preferred,
        but only when it is nested inside whatever contains *line* — that guard
        is what stops a call on a function's last line from binding to the next
        function down.
        """
        containing = self.symbol_at(rel_path, line)
        # A match *on* a symbol's own declaration line names that symbol, not
        # the first member under it (a gRPC servicer class, say).
        if containing is not None and containing.start_line == line:
            return containing
        following: IndexedSymbol | None = None
        for sym in self._by_file.get(rel_path, ()):
            if line < sym.start_line <= line + _DECLARATION_LOOKAHEAD and (
                following is None or sym.start_line < following.start_line
            ):
                following = sym
        if following is not None and (
            containing is None
            or containing.start_line <= following.start_line <= containing.end_line
        ):
            return following
        return containing

    def symbol_named(self, expression: str) -> IndexedSymbol | None:
        """The one symbol *expression* names in this repo, or None.

        *expression* may be qualified (``OrderHandlers.GetOrder``,
        ``handlers::ping``); the qualifier settles a member name that is
        ambiguous on its own, which is the common case for the handler shape
        this exists for (``Endpoint.HandleAsync``). A name that still resolves to
        more than one symbol is refused rather than guessed: which one the caller
        meant would otherwise be decided by index row order.

        ``::`` separates a qualifier too. Without it a Rust handler written
        ``handlers::ping`` is looked up whole, matches nothing, and the caller
        falls back to a line lookup that binds the route to its router builder.
        """
        parts = _QUALIFIER_RE.split(expression)
        found = self._by_name.get(parts[-1], ())
        if len(found) > 1 and len(parts) > 1:
            tail = parts[-2:]
            found = [s for s in found if _QUALIFIER_RE.split(s.qualified_name)[-2:] == tail]
        return found[0] if len(found) == 1 else None

    def external_import_edges(self) -> list[ExternalImport]:
        """Every ``imports`` edge leaving the repo, with the names it consumes."""
        return self._externals

    def java_calls(self) -> list[ExternalCallSite]:
        """The calls :meth:`load_java_calls` read."""
        return self._calls

    def public_symbols(self) -> list[IndexedSymbol]:
        """Symbols ingestion marked public, across the whole repo."""
        return [s for syms in self._by_file.values() for s in syms if s.visibility == "public"]

    async def close(self) -> None:
        # No engine means the caller built this over its own handle and owns it.
        if self._engine is None:
            return
        await _close_index_db(self._session, self._engine)


class WorkspaceIndex:
    """The open :class:`RepoIndex` for each workspace repo that has one.

    *openable* names repos not opened yet (alias to checkout path);
    :meth:`ensure` opens the ones a caller turns out to need, so a run that
    reads two repos does not load the symbols of two hundred.
    """

    def __init__(
        self, repos: dict[str, RepoIndex], openable: dict[str, Path] | None = None
    ) -> None:
        self._repos = repos
        self._openable = dict(openable or {})

    def get(self, alias: str) -> RepoIndex | None:
        return self._repos.get(alias)

    async def ensure(self, aliases: Collection[str]) -> None:
        """Open the index of each alias in *aliases* not opened yet. A repo that fails is skipped."""
        todo = [(a, self._openable.pop(a)) for a in sorted(aliases) if a in self._openable]
        tasks = [asyncio.create_task(open_repo_index(alias, path)) for alias, path in todo]
        try:
            opened = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            # Restore aliases before cleanup can re-raise a repeated cancellation.
            self._openable.update(todo)
            await _run_to_end(_close_opened(tasks))
            raise
        for (alias, _path), index in zip(todo, opened, strict=True):
            if isinstance(index, BaseException):
                _log.warning("Could not open the index for '%s'", alias, exc_info=index)
            elif index is not None:
                self._repos[alias] = index

    async def load_java_calls(self, aliases: Collection[str]) -> None:
        """:meth:`RepoIndex.load_java_calls` for each open repo of *aliases*.

        A repo that fails keeps its calls unknown.
        """
        todo = [a for a in sorted(aliases) if a in self._repos]
        loaded = await asyncio.gather(
            *(self._repos[a].load_java_calls() for a in todo), return_exceptions=True
        )
        for alias, result in zip(todo, loaded, strict=True):
            if isinstance(result, BaseException):
                _log.warning("Could not read the Java calls for '%s'", alias, exc_info=result)

    async def close(self) -> None:
        repos = list(self._repos.values())
        self._repos.clear()
        await _run_to_end(_close_indexes(repos))


async def _close_index_db(session: AsyncSession, engine: Any) -> None:
    async def close() -> None:
        try:
            await session.close()
        finally:
            await engine.dispose()

    await _run_to_end(close())


async def _run_to_end(cleanup: Coroutine[Any, Any, None]) -> None:
    """Finish *cleanup* however often the caller is cancelled, then re-raise.

    A shield holds off one cancellation. An anyio cancel scope, which MCP tool
    calls run under, cancels again on every pass of the loop, and the next one
    would reach the cleanup and leave its connection checked out.
    """
    task = asyncio.create_task(cleanup)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            # asyncio.wait never cancels the task it waits on.
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled = cancelled or exc
    if cancelled is None:
        return task.result()
    if not task.cancelled() and task.exception() is not None:
        _log.warning("Error closing index database", exc_info=task.exception())
    raise cancelled


async def _close_opened(tasks: list[asyncio.Task[RepoIndex | None]]) -> None:
    """gather settles every open before it re-raises a cancellation, so each
    index that opened is closed here and none finishes later with no owner.
    """
    results = await asyncio.gather(*tasks, return_exceptions=True)
    await _close_indexes([r for r in results if r is not None and not isinstance(r, BaseException)])


async def _close_indexes(indexes: list[RepoIndex]) -> None:
    """Close each index; one that fails is logged and the rest still close."""
    for index in indexes:
        try:
            await index.close()
        except Exception:
            _log.warning("Error closing index for '%s'", index.alias, exc_info=True)


async def checkout_repository(session: AsyncSession, repo_path: Path) -> Any:
    """The ``repositories`` row describing *repo_path*, or None in an empty index.

    A wiki.db normally holds one repository row; prefer the one recorded at
    this checkout when it holds more, since test runs and moved checkouts leave
    others behind. Newest first so the fallback is a decision rather than
    whatever order the scan returns.
    """
    from sqlalchemy import select

    from repowise.core.persistence.crud.repository import get_repository_by_path
    from repowise.core.persistence.models import Repository

    repo = await get_repository_by_path(session, str(repo_path))
    if repo is None:
        repo = (
            await session.execute(
                select(Repository).order_by(Repository.updated_at.desc()).limit(1)
            )
        ).scalar_one_or_none()
    return repo


async def open_repo_index(
    alias: str, repo_path: Path, held: StoredSymbols | None = None
) -> RepoIndex | None:
    """Open *repo_path*'s ``wiki.db`` read side, or None when it has no index.

    *held* is the symbols this process already read, used while the store has the same."""
    from .registry import open_repo_db, repo_db_path

    if not repo_db_path(repo_path).is_file():
        return None
    engine, session_factory = await open_repo_db(repo_path)

    session = session_factory()
    ok = False
    try:
        repo = await checkout_repository(session, repo_path)
        if repo is None:
            raise LookupError(f"No repository row in {repo_path}")
        index = RepoIndex(alias, repo_path, session, engine, repo_id=repo.id)
        await index._load(repo.id, held)
        ok = True
    finally:
        # BaseException too: a cancellation landing in _load would otherwise
        # leak the engine and its connection.
        if not ok:
            await _close_index_db(session, engine)
    return index


async def load_services_by_repo(repo_paths: Mapping[str, Path]) -> dict[str, RepoServices]:
    """The services of each repo in *repo_paths* (alias to checkout), from its stored build units.

    A repo with no index is one service. One whose index could not be read, or
    is from before units were stored, is left out, so a caller does not take it
    for a repo that lost its services (:func:`services_or_last`).
    """
    from repowise.core.build_units.services import NO_SERVICES, load_repo_services

    async def load(alias: str, session: Any, repo_id: str) -> RepoServices | None:
        services = await load_repo_services(session, repo_id)
        if services is None:
            _log.info("'%s' keeps its services until it is indexed again", alias)
        return services

    return await read_each_index(repo_paths, load, no_index=NO_SERVICES)


async def load_libraries_by_repo(
    repo_paths: Mapping[str, Path], services_by_repo: Mapping[str, RepoServices]
) -> dict[str, dict[str, tuple[str, ...]]]:
    """What each service of each repo ships (:func:`..build_units.services.load_libraries`).

    A repo with services that is not in it could not be read, or has no index.
    """
    from repowise.core.build_units.services import load_libraries

    async def load(alias: str, session: Any, repo_id: str) -> dict[str, tuple[str, ...]]:
        return await load_libraries(session, repo_id, services_by_repo[alias])

    # A repo of one service has no other to ship.
    split = {
        alias: path
        for alias, path in repo_paths.items()
        if alias in services_by_repo and services_by_repo[alias].paths
    }
    return await read_each_index(split, load, no_index=None)


async def load_package_dependencies_by_repo(
    repo_paths: Mapping[str, Path], services_by_repo: Mapping[str, RepoServices]
) -> dict[str, dict[tuple[str, str], BuildUnit]]:
    """What the services of each repo declare of each other
    (:func:`..build_units.services.load_package_dependencies`).

    A repo that is not in it could not be read, or has no index.
    """
    from repowise.core.build_units.services import load_package_dependencies

    async def load(alias: str, session: Any, repo_id: str) -> dict[tuple[str, str], BuildUnit]:
        services = services_by_repo[alias]
        return await load_package_dependencies(session, repo_id, services) if services.paths else {}

    known = {alias: path for alias, path in repo_paths.items() if alias in services_by_repo}
    return await read_each_index(known, load, no_index=None)


async def load_starts_by_repo(
    repo_paths: Mapping[str, Path], services_by_repo: Mapping[str, RepoServices]
) -> dict[str, dict[str, ServiceStarts]]:
    """What starts each service of each repo (:mod:`repowise.core.entries.by_service`).

    A repo whose index does not say is left out.
    """
    from repowise.core.build_units.services import NO_SERVICES
    from repowise.core.entries.by_service import load_service_starts

    async def load(alias: str, session: Any, repo_id: str) -> dict[str, ServiceStarts] | None:
        services = services_by_repo.get(alias, NO_SERVICES)
        return await load_service_starts(session, repo_id, repo_paths[alias], services)

    return await read_each_index(repo_paths, load, no_index=None)


async def read_each_index(
    repo_paths: Mapping[str, Path],
    load: Callable[[str, Any, str], Awaitable[_T | None]],
    *,
    no_index: _T | None = None,
) -> dict[str, _T]:
    """*load* over each repo's index, at once. One that failed or gave None is left out."""
    from .registry import open_repo_db, repo_db_path

    async def read(alias: str, repo_path: Path) -> _T | None:
        if not repo_db_path(repo_path).is_file():
            return no_index
        try:
            engine, session_factory = await open_repo_db(repo_path)
            session = session_factory()
            try:
                repo = await checkout_repository(session, repo_path)
                return no_index if repo is None else await load(alias, session, repo.id)
            finally:
                await _close_index_db(session, engine)
        except Exception:
            _log.warning("Could not read the index of '%s'", alias, exc_info=True)
            return None

    found = await asyncio.gather(*[read(a, p) for a, p in repo_paths.items()])
    return {a: s for a, s in zip(repo_paths, found, strict=True) if s is not None}


def services_or_last(
    loaded: Mapping[str, RepoServices],
    aliases: Iterable[str],
    contracts: Iterable[Contract],
    named: Mapping[str, RepoServices] | None = None,
) -> dict[str, RepoServices]:
    """*loaded*, and for each other repo of *aliases* the services its *contracts* were placed in.

    Contracts hold no names: *named* is where a caller that shows them had them last.
    """
    from repowise.core.build_units.services import RepoServices

    paths: dict[str, set[str]] = {a: set() for a in aliases if a not in loaded}
    for contract in contracts if paths else ():
        if contract.service and contract.repo in paths:
            paths[contract.repo].add(contract.service)
    names = {a: named[a].names if named and a in named else {} for a in paths}
    return {**loaded, **{a: RepoServices(tuple(p), names[a]) for a, p in paths.items()}}


async def open_workspace_index(
    ws_config: Any,
    workspace_root: Path,
    *,
    aliases: Collection[str] | None = None,
    deferred: bool = False,
) -> WorkspaceIndex:
    """Open every indexed repo in the workspace. A repo that fails is skipped.

    *aliases*, when given, restricts the open to those repos. *deferred* opens
    none of them yet: the caller opens what it needs with
    :meth:`WorkspaceIndex.ensure`.
    """
    openable = {
        e.alias: (workspace_root / e.path).resolve()
        for e in ws_config.repos
        if aliases is None or e.alias in aliases
    }
    index = WorkspaceIndex({}, openable)
    if not deferred:
        await index.ensure(list(openable))
    return index
