"""Repo-local store access: database URL, read sessions, schema reconcile."""

from __future__ import annotations

import contextlib
import functools
from pathlib import Path
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def get_db_url_for_repo(repo_path: Path) -> str:
    """Return a database URL for this repo.

    Prefers ``REPOWISE_DB_URL``, then the legacy ``REPOWISE_DATABASE_URL``.
    Otherwise defaults to the repo-local ``<repo>/.repowise/wiki.db``.
    """
    from repowise.core.persistence.database import resolve_db_url

    return resolve_db_url(repo_path)


STALE_INDEX_MESSAGE = (
    "This index was written by an older version of repowise; run `repowise update`."
)


class StaleIndexError(click.ClickException):
    """The store lacks a table or column this version reads, and could not be repaired."""

    #: Read by the root group as the run's telemetry ``failure_reason``.
    reason = "stale_index"

    def __init__(self) -> None:
        super().__init__(STALE_INDEX_MESSAGE)


@functools.lru_cache(maxsize=1)
def _note_damage(damage: tuple[str, str]) -> None:
    """Name a damaged index once on stderr, for a command that goes on without it."""
    click.echo(f"{damage[0]} Going on without it.\nTo fix it: {damage[1]}", err=True)


@contextlib.asynccontextmanager
async def repo_index_session(
    root: Path, *, reconcile: bool = True, required: bool = False
) -> AsyncIterator[tuple[AsyncSession, str] | None]:
    """Open the repo-local store for reading, yielding ``(session, repo_id)`` or ``None``.

    A scoring or scanning command must never fail because the index is absent
    or locked, so every storage error yields ``None`` instead. A damaged file is
    also named on stderr. ``required=True`` is for a command whose answer is the
    index: there the damage raises, since ``None`` would read as "no index yet"
    and send the user to a command that cannot fix it. The schema is
    reconciled only when a catalogue read finds it behind the models: the
    reconcile costs a read command 0.3 s and writes to the store, so a current
    store skips it. A store still behind after it raises :class:`StaleIndexError`,
    since every answer read from it would be missing what it lacks.

    ``reconcile=False`` never writes: a store behind the models yields ``None``.
    For a store this checkout only borrows (a linked worktree reading its main
    checkout's index), which must be read without being changed.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.cli import helpers as _facade  # patch point for tests
    from repowise.core.damaged_index import damaged_index
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.database import has_db_store, schema_behind

    # The configured store, which may live outside the repo (REPOWISE_DB_URL).
    if not has_db_store(root):
        yield None
        return
    # The stack keeps the session open across the yield and disposes the engine
    # on the way out, whether the caller left the block or raised inside it.
    async with contextlib.AsyncExitStack() as stack:
        opened: tuple[AsyncSession, str] | None = None
        try:
            url = _facade.get_db_url_for_repo(root)
            engine = create_engine(url)
            stack.push_async_callback(engine.dispose)
            if await schema_behind(engine):
                if not reconcile:
                    raise LookupError("store behind the models, not reconciled")
                await _facade.reconcile_schema_best_effort(url)
                if await schema_behind(engine):
                    raise StaleIndexError
            factory = create_session_factory(engine)
            session = await stack.enter_async_context(get_session(factory))
            # Adopts a moved or copied store's only row when it is this checkout's.
            repo = await get_repository_by_path(session, str(root))
            if repo is not None:
                opened = (session, repo.id)
        except (SQLAlchemyError, OSError, LookupError) as exc:
            if damage := damaged_index(exc):
                if required:
                    raise
                _note_damage(damage)
            opened = None
        yield opened


@contextlib.asynccontextmanager
async def open_index(root: Path) -> AsyncIterator[async_sessionmaker[AsyncSession] | None]:
    """Yield sessions on the store of *root*, or ``None`` where there is none.

    For a command whose answer is the index. The store is never made here: an
    empty one would make the repository look indexed to the next command. A
    storage error reaches the caller, unlike in :func:`repo_index_session`.
    """
    from repowise.cli import helpers as _facade  # patch point for tests
    from repowise.core.persistence import create_engine, create_session_factory
    from repowise.core.persistence.database import has_db_store

    # Before the URL is asked for: working out the default one makes .repowise/.
    if not has_db_store(root):
        yield None
        return
    url = _facade.get_db_url_for_repo(root)
    await _facade.reconcile_schema_best_effort(url)
    engine = create_engine(url)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def adopt_moved_repo_best_effort(root: Path) -> bool:
    """Point a moved or copied checkout's only repository row at *root*.

    See :func:`repowise.core.persistence.crud.adopt_moved_repository_best_effort`.
    """
    from repowise.core.persistence.crud import adopt_moved_repository_best_effort

    return await adopt_moved_repository_best_effort(root)


#: Busy timeout for the reconcile's own connection. The engine default is 30s,
#: sized for bulk graph-edge writes; inheriting it here is a trap, because a
#: read command opens several engines (``status`` four, ``doctor`` five) and a
#: store locked by a concurrent ``repowise update`` would stall each one in
#: turn — measured at 133s of silence for ``status`` before this was bounded.
#: The reconcile is a best-effort secondary write, so it takes the same lever
#: issue #326 gave the cost tracker: fail fast and be dropped rather than block.
_RECONCILE_BUSY_TIMEOUT_MS = 2000


async def reconcile_schema_best_effort(db_url: str) -> None:
    """Back-fill additive schema drift on the store at *db_url*, best-effort.

    An index built by an older repowise is missing whatever columns the models
    have gained since, and the ORM then fails with a raw ``no such column`` on
    the first query — which for a read command means every read. ``init_db``
    back-fills those columns in place and is idempotent, so the CLI pairs it
    with ``create_engine`` where a command opens a store, the way the MCP
    server, the workspace registry and the FastAPI app already do in their
    lifespans. :func:`repo_index_session` runs it only on a store found behind.

    Opportunistic, not a precondition, which is the part worth having in one
    place. Reconciling needs a write, and a store can be read-only or
    exclusively locked by a concurrent ``repowise update``. Aborting there would
    be a regression twice over: a store already on the current schema needs no
    DDL and would have read fine, and where the drift is real the following
    query fails with the ``no such column`` that the failure shield turns into
    "this index predates the installed repowise, run repowise update" — a
    better answer than whichever write error stopped the repair.

    Takes a URL rather than an engine so the repair runs on its own short-timeout
    connection: the caller's engine keeps the full 30s window for the work it was
    opened to do, and a contended repair gives up in two seconds instead of
    stalling the command behind it.

    Never CREATES a store. ``init_db`` on a fresh path would materialise a
    42-table file, so a read command run in a repo that was never indexed would
    leave a database behind where the user expects "not indexed yet".

    A plugin storage revision that failed or changed after it applied is a
    defect in the plugin, not a store this command cannot write, so that error
    still reaches the caller.
    """
    from repowise.core.persistence import create_engine, init_db
    from repowise.core.registry.storage_migrations import StorageMigrationError

    if _missing_sqlite_file(db_url):
        return

    engine = create_engine(db_url, busy_timeout_ms=_RECONCILE_BUSY_TIMEOUT_MS)
    try:
        try:
            await init_db(engine)
        except StorageMigrationError:
            raise
        except Exception:
            pass
    finally:
        with contextlib.suppress(Exception):
            await engine.dispose()


def _missing_sqlite_file(db_url: str) -> bool:
    """True when *db_url* names a SQLite file that does not exist yet.

    Only SQLite is checked: a server-backed URL has no file to create, and the
    caller is not the component that decides whether that database should exist.
    """
    if not db_url.startswith("sqlite"):
        return False
    _, sep, tail = db_url.partition(":///")
    if not sep or not tail or tail.startswith(":memory:"):
        return False
    return not Path(tail).exists()


def db_configured() -> bool:
    """True when ``REPOWISE_DB_URL`` or ``REPOWISE_DATABASE_URL`` is set.

    The DB may still be the repo-local ``wiki.db`` default — the file
    existence check the callers pair this with decides that.
    """
    from repowise.core.persistence import get_configured_db_url

    return get_configured_db_url() is not None
