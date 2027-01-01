"""CRUD operations for the repository domain (repowise persistence layer).

Split out of the former monolithic ``crud.py``; ``crud/__init__.py`` re-exports
every public name, so existing imports are unaffected.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import time
import zlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ...forges import read_remote_url, strip_credentials
from ...git_head import read_head_commit, resolve_git_dir
from ...repo_config import FILE_SETTING_KEYS
from ...utc import as_utc
from ..models import (
    GenerationJob,
    Page,
    PageVersion,
    Repository,
    WebhookEvent,
    _new_uuid,
    _now_utc,
)
from ._shared import _VALID_JOB_STATUSES, run_sync
from .page_rekey import rekey_repo_level_pages

_log = logging.getLogger(__name__)
_T = TypeVar("_T")

# ---------------------------------------------------------------------------
# Repository CRUD
# ---------------------------------------------------------------------------


async def upsert_repository(
    session: AsyncSession,
    *,
    name: str,
    local_path: str,
    url: str | None = None,
    default_branch: str | None = None,
    settings: dict | None = None,
    head_commit: str | None = None,
    stamp_head: bool = False,
    repo_id: str | None = None,
) -> Repository:
    """Create or update a repository record.

    Lookup is by ``local_path`` (the canonical key for local repositories).

    ``repo_id`` fixes the primary key when the row is *created*. The server
    keeps a registry row for each repo in its primary database and the
    canonical row in the repo-local ``wiki.db``; both must share one id so
    per-repo session routing keyed by that id resolves consistently. Ignored
    when a row for ``local_path`` already exists (the existing id wins).

    ``url``, ``default_branch`` and ``settings`` overwrite an existing row only
    when passed; ``None`` keeps the stored value, so a command that only needs
    the row never resets a ``master`` branch to ``main``. Pass ``""`` to clear
    the url. An empty branch counts as not passed, since a repository always
    has one. When the call creates the row or records a sync and leaves either
    one unset, it is read from git: the remote url (``origin``, else
    ``upstream``) with credentials removed, and the default branch. A value
    git cannot give keeps the stored one, and a new row defaults to ``""``
    and ``"main"``.

    ``head_commit`` records the git commit the index was built against — the
    value the MCP ``_meta`` freshness check compares to the live HEAD. A new
    row always gets one: the passed value, else ``local_path``'s git HEAD read
    via plain file I/O (no ``git`` subprocess). An existing row's commit moves
    only when the caller records a sync, by passing ``head_commit`` or
    ``stamp_head=True`` (read HEAD). Callers that only need the row, such as
    decisions, scans and server registration, leave it alone: moving it there
    made the database claim an index at HEAD while ``state.json`` still named
    the last real sync. ``updated_at`` (see :func:`index_synced_at`) moves with
    the commit stamp for the same reason.

    A repo-local store (``<local_path>/.repowise/wiki.db``) holds one
    repository. When its single row names another directory because the repo
    was moved or copied with its index, the row is re-pointed at ``local_path``
    (see :func:`_relocated_row`) instead of a second row being added, and a
    rename moves the repo-level pages to the ids the new folder name builds
    (see :func:`rekey_repo_level_pages`, #5366).
    """
    result = await session.execute(select(Repository).where(Repository.local_path == local_path))
    repo = result.scalar_one_or_none()
    relocated = False
    if repo is None:
        # A write must not split the store when git cannot answer.
        repo = await _relocated_row(session, local_path, adopt_undecided=True)
        relocated = repo is not None

    stamping = repo is None or stamp_head or head_commit is not None
    resolved_head = (head_commit or _read_head_commit(local_path)) if stamping else None
    if stamping and (url is None or not default_branch):
        # Off the event loop: the branch read runs git, and the server awaits this.
        git_url, git_branch = await asyncio.to_thread(_read_git_remote, local_path)
        url = git_url if url is None else url
        default_branch = default_branch or git_branch

    if repo is None:
        repo = Repository(
            id=repo_id or _new_uuid(),
            name=name,
            local_path=local_path,
            url=url or "",
            default_branch=default_branch or "main",
            settings_json=json.dumps(keep_analysis_ran(None, settings or {})),
            head_commit=resolved_head,
        )
        session.add(repo)
    else:
        if relocated and repo.name != name:
            # The re-point changed the folder the repo-level page ids are
            # built from; move the stored pages with it (#5366) or the
            # overview is rebuilt from scratch under the new id while the
            # old page is left behind never to be found again.
            await rekey_repo_level_pages(
                session, repository_id=repo.id, old_name=repo.name, new_name=name
            )
        repo.name = name
        if url is not None:
            repo.url = url
        if default_branch:
            repo.default_branch = default_branch
        if settings is not None:
            repo.settings_json = json.dumps(keep_analysis_ran(repo.settings_json, settings))
        # Only advance the stamp when we could read a real commit; never blank
        # out a previously recorded one (e.g. a transient non-checkout path).
        if resolved_head:
            repo.head_commit = resolved_head
        if stamping:
            repo.updated_at = _now_utc()

    if relocated or stamping:
        await _adopt_savings_ledger(session, local_path)
    await session.flush()
    return repo


def index_synced_at(repo: Repository | None) -> datetime | None:
    """When *repo*'s index last synced to the checkout, timezone-aware, or ``None``.

    The one "indexed at" every surface reports. Only a sync moves it: an index
    run's stamping :func:`upsert_repository` and git-totals write, and the
    "up to date" re-stamp in ``reconcile_repo_head_commit``.
    """
    return as_utc(getattr(repo, "updated_at", None))


ANALYSIS_RAN_KEY = "analysis_ran_at"


def _settings_dict(raw: str | None) -> dict:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


#: ``[{"path", "url"}]`` of the ``.gitmodules`` entries the last index skipped.
#: Absent when there are none.
UNINDEXED_SUBMODULES_KEY = "unindexed_submodules"


TECH_STACK_KEY = "tech_stack"

#: ``{name: failed runs}`` of the names in documents the last doc drift check got
#: no answer for from git. Absent when there are none.
UNANSWERED_DOC_NAMES_KEY = "unanswered_doc_names"

SERVER_OWNED_SETTINGS_KEYS = frozenset(
    {ANALYSIS_RAN_KEY, UNINDEXED_SUBMODULES_KEY, TECH_STACK_KEY, UNANSWERED_DOC_NAMES_KEY}
)


def keep_analysis_ran(old_json: str | None, new_settings: dict) -> dict:
    """Carry the index-written keys (stage stamps, skipped submodules) across a
    wholesale settings replace."""
    old = _settings_dict(old_json)
    request_owned = SERVER_OWNED_SETTINGS_KEYS.union(FILE_SETTING_KEYS)
    kept = {k: v for k, v in old.items() if k not in request_owned}
    kept.update((k, v) for k, v in new_settings.items() if k not in SERVER_OWNED_SETTINGS_KEYS)
    kept.update((k, old[k]) for k in SERVER_OWNED_SETTINGS_KEYS if k in old)
    return kept


def unindexed_submodules(repo: Repository | None) -> list[dict[str, str]]:
    """The submodules *repo*'s last index skipped, as ``{"path", "url"}``."""
    stored = _settings_dict(getattr(repo, "settings_json", None)).get(UNINDEXED_SUBMODULES_KEY)
    if not isinstance(stored, list):
        return []
    return [s for s in stored if isinstance(s, dict) and isinstance(s.get("path"), str)]


def record_unindexed_submodules(repo: Repository, submodules: list[dict[str, str]]) -> None:
    """Store *submodules* on *repo*'s settings; an empty list clears the key."""
    _record_or_clear(repo, UNINDEXED_SUBMODULES_KEY, list(submodules))


def unanswered_doc_names(repo: Repository | None) -> dict[str, int]:
    """What :func:`record_unanswered_doc_names` stored on *repo*."""
    stored = _settings_dict(getattr(repo, "settings_json", None)).get(UNANSWERED_DOC_NAMES_KEY)
    if not isinstance(stored, dict):
        return {}
    return {name: tries for name, tries in stored.items() if isinstance(tries, int)}


def record_unanswered_doc_names(repo: Repository, names: dict[str, int]) -> None:
    """Store the names the next update looks up again; an empty dict clears the key."""
    _record_or_clear(repo, UNANSWERED_DOC_NAMES_KEY, names)


def _record_or_clear(repo: Repository, key: str, value: list | dict) -> None:
    settings = _settings_dict(repo.settings_json)
    if value:
        settings[key] = value
    elif settings.pop(key, None) is None:
        return
    repo.settings_json = json.dumps(settings)


async def stamp_analysis_ran(
    session: AsyncSession, repository_id: str, stage: str, *, whole_repo: bool = True
) -> None:
    """Record that *stage* ("security" or "dead_code") just persisted a result.

    Called only on the success path of the stage's own write, so the stamp
    proves the stage ran, which a completed index job does not. A write for
    the whole repository clears the stage's failure stamp; one scoped to some
    files leaves it, as the rest still hold what the failed run left.
    """
    clear = failed_stage(stage) if whole_repo else None
    await _write_stamp(session, repository_id, stage, clear=clear)


def failed_stage(stage: str) -> str:
    """The stamp key that records *stage* failing on the last run that tried it."""
    return f"{stage}_failed"


async def stamp_analysis_failed(session: AsyncSession, repository_id: str, stage: str) -> None:
    """Record that *stage* raised on this run, so its stored result is not served as current.

    The success stamp stays: it still says when the stage last finished.
    """
    await _write_stamp(session, repository_id, failed_stage(stage))


async def _write_stamp(
    session: AsyncSession, repository_id: str, key: str, *, clear: str | None = None
) -> None:
    repo = await session.get(Repository, repository_id)
    if repo is None:
        return
    settings = _settings_dict(repo.settings_json)
    stamps = settings.get(ANALYSIS_RAN_KEY)
    if not isinstance(stamps, dict):
        stamps = {}
    stamps[key] = datetime.now(UTC).isoformat()
    if clear:
        stamps.pop(clear, None)
    settings[ANALYSIS_RAN_KEY] = stamps
    repo.settings_json = json.dumps(settings)
    await session.flush()


def _read_head_commit(local_path: str) -> str | None:
    """Return the repo's current git HEAD SHA via plain file I/O, or None.

    Dependency-free (no ``git`` binary, no gitpython). Returns ``None`` when
    *local_path* is not a git checkout (hosted/ephemeral indexes) or the ref
    can't be resolved. A linked worktree or submodule keeps ``.git`` as a
    ``gitdir:`` pointer file; the shared reader follows that pointer and
    resolves the branch against the common dir, so the stored commit is the
    worktree's own.

    The MCP ``_meta.read_live_head`` reader calls the same helper. The old
    ``is_dir()`` guard treated a pointer file as non-git on both sides so the
    written commit and the read-back comparison stayed symmetric; they still
    share one implementation, and a ``None`` read still never blanks a
    commit already stored.
    """
    return read_head_commit(local_path)


def _read_git_remote(local_path: str) -> tuple[str | None, str | None]:
    """``(remote url without credentials, default branch)``, ``None`` where git has no answer."""
    git_dir = resolve_git_dir(local_path)
    # Without a HEAD git would search parent directories and answer for another repo.
    if git_dir is None or not (git_dir / "HEAD").is_file():
        return None, None
    # Deferred: git_refs pulls in the change-risk stack, which a session open never needs.
    from ...git_refs import default_branch

    remote = read_remote_url(local_path)
    return (strip_credentials(remote) if remote else None), default_branch(local_path)


def _same_dir(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def _store_dir(session: AsyncSession) -> Path | None:
    """The directory whose own ``.repowise/wiki.db`` backs *session*, or ``None``.

    A configured database is shared by contract, wherever its file sits.
    """
    from ..database import get_configured_db_url

    if get_configured_db_url() is not None:
        return None
    bind = session.bind
    url = getattr(bind, "url", None)
    database = getattr(url, "database", None)
    if not database or not str(getattr(url, "drivername", "")).startswith("sqlite"):
        return None
    db_file = Path(database)
    if db_file.name != "wiki.db" or db_file.parent.name != ".repowise":
        return None
    return db_file.parent.parent


#: ``(store dir, row id, checkout path, checkout HEAD)`` whose row git said is
#: another repo's, with when git said so. A miss on every path-keyed read does
#: not rerun the git checks; a new HEAD or a re-indexed store misses the entry,
#: and an entry older than _REJECTION_TTL_S is checked again, since a fetch can
#: bring the indexed commit in without moving HEAD.
_REJECTED_ROWS: dict[tuple[str, str, str, str], float] = {}
_REJECTION_TTL_S = 60.0


async def _relocated_row(
    session: AsyncSession, local_path: str, *, adopt_undecided: bool = False
) -> Repository | None:
    """The single row of ``local_path``'s own store, re-pointed at ``local_path``.

    A repo moved, renamed or copied together with its ``.repowise`` keeps the
    old ``local_path`` in its row. Adding a second row there split the index:
    servers resolving "the" repository picked the stale one. Only a store that
    lives in ``local_path`` and holds exactly one row is re-pointed, and only
    when that row is this checkout's (see :func:`_same_checkout`). Any other
    store (a configured or shared database, a server registry) keeps one row
    per path. When git could not run, ``adopt_undecided`` decides: a write
    (``upsert_repository``) adopts instead of adding a second row, a read
    reports the repo unindexed for that call and asks again next time.
    """
    store_dir = _store_dir(session)
    if store_dir is None or not _same_dir(store_dir, local_path):
        return None
    rows = (await session.scalars(select(Repository).limit(2))).all()
    if len(rows) != 1:
        return None
    repo = rows[0]
    # The checkout's HEAD is in the key: a pull or checkout that brings the
    # indexed commit in moves it, and the row is checked again.
    key = (str(store_dir), repo.id, local_path, _read_head_commit(local_path) or "")
    rejected_at = _REJECTED_ROWS.get(key)
    if rejected_at is not None and time.monotonic() - rejected_at < _REJECTION_TTL_S:
        return None
    same = await asyncio.to_thread(_same_checkout, repo, local_path)
    if same is False:
        # Only git's own answer is remembered; a failed git call is retried.
        _REJECTED_ROWS[key] = time.monotonic()
        return None
    if same is None and not adopt_undecided:
        return None
    _log.info("Index moved from %s to %s; updating its repository row", repo.local_path, local_path)
    repo.local_path = local_path
    return repo


async def _adopt_savings_ledger(session: AsyncSession, local_path: str) -> None:
    """File the savings ledger of ``local_path``'s own store under ``local_path``.

    Runs on a re-point and on every sync, so a relocation that failed on a busy
    sidecar, or happened before the ledger followed the row, is picked up later.
    """
    store_dir = _store_dir(session)
    if store_dir is None or not _same_dir(store_dir, local_path):
        return
    from ...savings.recorder import relocate_ledger

    await asyncio.to_thread(relocate_ledger, local_path)


def _same_checkout(repo: Repository, local_path: str) -> bool | None:
    """Whether *repo*'s row describes the checkout at *local_path*, None when git failed.

    Called only for the single row of *local_path*'s own store, so the row is
    this checkout's unless git says otherwise: when the row names an indexed
    commit and *local_path* is a git checkout, they must share that commit,
    the remote url, or history (the indexed commit is reachable here). Where
    the old directory sits plays no part: an index built on another machine
    names a path that never exists here, and an unrelated repo's index copied
    in is still another repo.
    """
    head = repo.head_commit
    current = _read_head_commit(local_path)
    if not head or not current or head == current:
        return True
    remote = read_remote_url(local_path)
    if repo.url and remote and strip_credentials(remote) == repo.url:
        return True
    return _has_commit(local_path, head)


def _has_commit(local_path: str, sha: str) -> bool | None:
    """Whether *sha* is a commit in *local_path*, or None when git could not run."""
    from ...analysis.git_cli import run_git

    try:
        return run_git(["cat-file", "-e", f"{sha}^{{commit}}"], cwd=local_path).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None


async def set_repo_function_churn(
    session: AsyncSession, repo_id: str, churn: dict[str, list[Any]] | None, p80: int | None
) -> None:
    """Store each file's function changes (``analysis.health.function_churn``)
    and their 80th percentile. Without the changes, no percentile keeps the stored one.

    Deliberately not folded into :func:`update_repo_git_totals`: that one
    carries whole-history git totals, and this is a health quantity that
    happens to live on the same row. No-ops on a missing repo.
    """
    repo = await session.get(Repository, repo_id)
    if repo is None:
        return
    repo.function_churn = None if churn is None else _packed(churn)
    if p80 or churn is not None:
        repo.function_mod_p80 = p80


async def get_repo_function_churn(
    session: AsyncSession, repo_id: str
) -> tuple[dict[str, list[Any]] | None, int | None]:
    """What :func:`set_repo_function_churn` stored. No changes for an index from
    before they were kept, or whose stored ones cannot be read."""
    row = (
        await session.execute(
            select(Repository.function_churn, Repository.function_mod_p80).where(
                Repository.id == repo_id
            )
        )
    ).one_or_none()
    if row is None:
        return None, None
    packed, p80 = row
    if packed is None:
        return None, p80
    try:
        return json.loads(zlib.decompress(packed)), p80
    except (ValueError, zlib.error) as exc:
        _log.warning("function_churn_unreadable repo_id=%s error=%r", repo_id, exc)
        return None, p80


async def get_repo_function_mod_p80(session: AsyncSession, repo_id: str) -> int | None:
    """The bar to judge function hotspots by before this run's changes are counted.

    What the last full index measured. An index from before that was stored takes it
    from the ``git_function_blame`` rollup, which keeps one row for a file's same-named
    functions: closer than the changed files alone, still not the full index's number.
    """
    from ...stats import percentile
    from .git import get_git_function_mod_counts

    row = (
        await session.execute(
            select(Repository.function_mod_p80, Repository.function_churn.is_(None)).where(
                Repository.id == repo_id
            )
        )
    ).one_or_none()
    if row is None:
        return None
    p80, uncounted = row
    if p80 or not uncounted:
        return p80
    return percentile(await get_git_function_mod_counts(session, repo_id), 0.8)


def _packed(churn: dict[str, list[Any]]) -> bytes:
    # By path, for equal bytes; the details inside keep the order a finding stores them in.
    text = json.dumps(dict(sorted(churn.items())), separators=(",", ":"), ensure_ascii=False)
    return zlib.compress(text.encode("utf-8", "surrogatepass"))


async def update_repo_git_totals(
    session: AsyncSession,
    repo_id: str,
    *,
    total_commit_count: int | None = None,
    total_merge_commit_count: int | None = None,
    first_commit_at: datetime | None = None,
    total_contributor_count: int | None = None,
    first_commit_author: str | None = None,
    first_commit_subject: str | None = None,
    total_lines_added: int | None = None,
    total_lines_deleted: int | None = None,
    churn_anchor_sha: str | None = None,
) -> None:
    """Store a repo's whole-history git totals, captured at index time (#730).

    The per-commit ``git_commits`` table is bounded to the newest N commits, so
    the stats page must read true project age / commit / contributor counts from
    these repo-level fields instead of that sample. Each argument is applied
    only when non-``None`` so a partial capture never blanks a value a previous
    index stored. No-ops on a missing repo or all-``None`` input.
    """
    updates = {
        "total_commit_count": total_commit_count,
        "total_merge_commit_count": total_merge_commit_count,
        "first_commit_at": first_commit_at,
        "total_contributor_count": total_contributor_count,
        "first_commit_author": first_commit_author,
        "first_commit_subject": first_commit_subject,
        "total_lines_added": total_lines_added,
        "total_lines_deleted": total_lines_deleted,
        # Rides with the churn pair by construction: the capture sets it only
        # when the walk produced numbers, so "applied only when non-None" keeps
        # anchor and totals moving together rather than letting one advance
        # past the other.
        "churn_anchor_sha": churn_anchor_sha,
    }
    if all(v is None for v in updates.values()):
        return
    repo = await session.get(Repository, repo_id)
    if repo is None:
        return
    for attr, value in updates.items():
        if value is not None:
            setattr(repo, attr, value)
    # Index persist is the only caller, so this is a sync; it also moves the
    # stamp ``index_stamp`` caches whole-history answers on.
    repo.updated_at = _now_utc()
    await session.flush()


async def get_repository(session: AsyncSession, repo_id: str) -> Repository | None:
    """Return a Repository by primary key, or None."""
    return await session.get(Repository, repo_id)


async def own_store_repository(session: AsyncSession) -> Repository | None:
    """The only row of a store that sits in the checkout the row names, else None.

    Such a store has nothing to relocate, so a reader with no path in mind
    (a workspace member opened under the root's path) needs no lookup by path.
    Another spelling of the checkout does: the lookup rewrites it.
    """
    store_dir = _store_dir(session)
    if store_dir is None:
        return None
    rows = (await session.scalars(select(Repository).limit(2))).all()
    return rows[0] if len(rows) == 1 and rows[0].local_path == str(store_dir) else None


async def get_repository_by_path(session: AsyncSession, local_path: str) -> Repository | None:
    """Return the Repository at *local_path*, or None.

    A row whose ``local_path`` equals *local_path* wins. On a miss, the single
    row of *local_path*'s own store is adopted when it is this checkout's (see
    :func:`_relocated_row`): an index built in one directory and moved or
    copied to another (another machine, a renamed folder) still names the old
    path, and every reader keyed on the path would call the repo unindexed.
    The row is re-pointed at *local_path* and its repo-level pages re-keyed to
    the folder name there (#5366), once, so later lookups hit the exact path.
    A configured or shared store, a store with two or more rows, or a row from
    another repo is never adopted.
    """
    result = await session.execute(select(Repository).where(Repository.local_path == local_path))
    repo = result.scalar_one_or_none()
    if repo is not None:
        return repo
    return await _adopt_relocated_row(session, local_path)


def read_repo_store(
    repo_path: Path, read: Callable[[AsyncSession, Repository], Awaitable[_T]]
) -> _T | None:
    """What *read* gives for *repo_path*'s row, or None without a store or a row. For sync code.

    A store an older repowise wrote can lack a column the models read; it is
    brought up to date first, as every update does.
    """
    from sqlalchemy.exc import OperationalError

    from ..database import (
        create_engine,
        create_session_factory,
        get_session,
        has_db_store,
        init_db,
        resolve_db_url,
        schema_behind,
    )

    async def _ask(engine: AsyncEngine) -> _T | None:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            return None if repo is None else await read(session, repo)

    async def _read() -> _T | None:
        engine = create_engine(resolve_db_url(repo_path))
        try:
            try:
                return await _ask(engine)
            except OperationalError:
                if not await schema_behind(engine):
                    raise
            await init_db(engine)
            return await _ask(engine)
        finally:
            await engine.dispose()

    return run_sync(_read) if has_db_store(repo_path) else None


async def _adopt_relocated_row(session: AsyncSession, local_path: str) -> Repository | None:
    """Re-point and return the store's only row when it is *local_path*'s, else None.

    Runs inside a savepoint: a read-only caller (the MCP server, status,
    doctor) that cannot write, say because an update holds the lock, gets
    ``None`` as before the store was moved, never a storage error or a
    half-done move. The savings ledger follows only after the row moved.
    """
    from sqlalchemy.exc import SQLAlchemyError

    try:
        async with session.begin_nested():
            repo = await _relocated_row(session, local_path)
            if repo is None:
                return None
            old_name, new_name = repo.name, Path(local_path).name
            if old_name != new_name:
                # The folder the repo-level page ids are built from moved with
                # the store; re-key now, before the exact-path lookup stops
                # missing and the name change becomes invisible (#5366).
                await rekey_repo_level_pages(
                    session, repository_id=repo.id, old_name=old_name, new_name=new_name
                )
                repo.name = new_name
    except (SQLAlchemyError, OSError) as exc:
        _log.debug("Could not adopt the moved index's row for %s: %s", local_path, exc)
        return None
    await _adopt_savings_ledger(session, local_path)
    return repo


async def adopt_moved_repository(session: AsyncSession, local_path: str) -> Repository | None:
    """Return the repository row for *local_path*, adopting a moved store's only row.

    Kept for the update path, which adopts before it writes so
    :func:`upsert_repository` never inserts a second row. The rule lives in
    :func:`get_repository_by_path`, which every reader shares.
    """
    return await get_repository_by_path(session, local_path)


async def adopt_moved_repository_best_effort(root: Path) -> bool:
    """Point a moved or copied checkout's only repository row at *root*.

    Run once before an update reads or writes by path: in a moved checkout the
    exact-path lookups miss, and the update would insert a second row. See
    :func:`adopt_moved_repository` for the rule.

    Returns True when a row was rewritten. Never raises and never creates a
    store: a missing store, a locked one or a storage error leaves the update
    to behave exactly as it did before.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from ..database import (
        create_engine,
        create_session_factory,
        get_session,
        has_db_store,
        resolve_db_url,
    )

    if not has_db_store(root):
        return False
    engine = None
    try:
        engine = create_engine(resolve_db_url(root))
        async with get_session(create_session_factory(engine)) as session:
            exact = select(Repository.id).where(Repository.local_path == str(root))
            if (await session.execute(exact)).first() is not None:
                return False
            return await _adopt_relocated_row(session, str(root)) is not None
    except (SQLAlchemyError, OSError):
        return False
    finally:
        if engine is not None:
            await engine.dispose()


async def delete_repository(session: AsyncSession, repo_id: str) -> bool:
    """Delete a repository and all cascaded children.

    Returns True if deleted, False if not found.

    Collect page IDs before the cascade and remove any separate search
    entries after the caller commits the deletion.

    ``PageVersion`` is swept explicitly first. Its ``page_id`` foreign key is
    declared without ``ondelete="CASCADE"``, so the cascade that removes the
    repository's ``Page`` rows leaves the snapshots pointing at rows that no
    longer exist and SQLite aborts the whole statement with ``FOREIGN KEY
    constraint failed``. The pipeline's page-pruning paths already pre-delete
    snapshots for exactly this reason; deletion is the one path that did not.
    """
    repo = await session.get(Repository, repo_id)
    if repo is None:
        return False
    await session.execute(delete(PageVersion).where(PageVersion.repository_id == repo_id))
    await session.delete(repo)
    await session.flush()
    return True


async def list_page_ids(session: AsyncSession, repository_id: str) -> list[str]:
    """Return all page IDs for a repository (lightweight, ID-only query)."""
    result = await session.execute(select(Page.id).where(Page.repository_id == repository_id))
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# GenerationJob CRUD
# ---------------------------------------------------------------------------


async def upsert_generation_job(
    session: AsyncSession,
    *,
    repository_id: str,
    status: str = "pending",
    provider_name: str = "",
    model_name: str = "",
    total_pages: int = 0,
    config: dict | None = None,
    job_id: str | None = None,
) -> GenerationJob:
    """Insert a new GenerationJob (jobs are append-only)."""
    job = GenerationJob(
        id=job_id or _new_uuid(),
        repository_id=repository_id,
        status=status,
        provider_name=provider_name,
        model_name=model_name,
        total_pages=total_pages,
        config_json=json.dumps(config or {}),
    )
    session.add(job)
    await session.flush()
    return job


async def get_generation_job(session: AsyncSession, job_id: str) -> GenerationJob | None:
    """Return a GenerationJob by primary key, or None."""
    return await session.get(GenerationJob, job_id)


async def claim_pending_job(session: AsyncSession, job_id: str) -> GenerationJob | None:
    """Mark a pending job running and return it to the winning worker."""
    now = _now_utc()
    return await session.scalar(
        update(GenerationJob)
        .where(GenerationJob.id == job_id, GenerationJob.status == "pending")
        .values(
            status="running",
            updated_at=now,
            started_at=func.coalesce(GenerationJob.started_at, now),
        )
        .returning(GenerationJob)
    )


async def finish_job_if_status(
    session: AsyncSession,
    job_id: str,
    *,
    expected_statuses: tuple[str, ...],
    status: str,
    reason: str,
) -> None:
    """Write a background job's terminal status if the row is still in scope."""
    now = _now_utc()
    await session.execute(
        update(GenerationJob)
        .where(GenerationJob.id == job_id, GenerationJob.status.in_(expected_statuses))
        .values(status=status, updated_at=now, finished_at=now, error_message=reason)
    )


async def update_job_status(
    session: AsyncSession,
    job_id: str,
    status: str,
    *,
    completed_pages: int | None = None,
    failed_pages: int | None = None,
    current_level: int | None = None,
    total_pages: int | None = None,
    error_message: str | None = None,
) -> GenerationJob:
    """Update the mutable fields of a GenerationJob.

    Raises:
        ValueError: If *status* is not a recognised value.
        LookupError: If *job_id* does not exist.
    """
    if status not in _VALID_JOB_STATUSES:
        raise ValueError(
            f"Unknown job status {status!r}. Valid values: {sorted(_VALID_JOB_STATUSES)}"
        )

    job = await session.get(GenerationJob, job_id)
    if job is None:
        raise LookupError(f"No GenerationJob with id={job_id!r}")

    job.status = status
    job.updated_at = _now_utc()

    if completed_pages is not None:
        job.completed_pages = completed_pages
    if failed_pages is not None:
        job.failed_pages = failed_pages
    if current_level is not None:
        job.current_level = current_level
    if total_pages is not None:
        job.total_pages = total_pages
    if error_message is not None:
        job.error_message = error_message

    if status == "running" and job.started_at is None:
        job.started_at = _now_utc()
    if status in ("completed", "failed", "cancelled"):
        job.finished_at = _now_utc()

    await session.flush()
    return job


# ---------------------------------------------------------------------------
# WebhookEvent CRUD
# ---------------------------------------------------------------------------


async def store_webhook_event(
    session: AsyncSession,
    *,
    provider: str,
    event_type: str,
    payload: dict,
    repository_id: str | None = None,
    delivery_id: str = "",
) -> WebhookEvent:
    """Append a new WebhookEvent record."""
    event = WebhookEvent(
        id=_new_uuid(),
        repository_id=repository_id,
        provider=provider,
        event_type=event_type,
        delivery_id=delivery_id,
        payload_json=json.dumps(payload),
        processed=False,
    )
    session.add(event)
    await session.flush()
    return event


async def mark_webhook_processed(
    session: AsyncSession, event_id: str, *, job_id: str | None = None
) -> None:
    """Mark a WebhookEvent as processed and optionally link it to a job."""
    event = await session.get(WebhookEvent, event_id)
    if event is None:
        raise LookupError(f"No WebhookEvent with id={event_id!r}")
    event.processed = True
    if job_id is not None:
        event.job_id = job_id
    await session.flush()
