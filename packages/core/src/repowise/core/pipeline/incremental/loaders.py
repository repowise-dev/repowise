"""Reads of the stored index that the incremental analysis scores against."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, MutableMapping
from pathlib import Path
from typing import Any, TypeVar

from repowise.core.ingestion.symbol_identity import file_of_symbol

from ._common import LogFn, _noop_log

_Read = TypeVar("_Read")


def _has_store(repo_path: Any) -> bool:
    """Whether a stored index exists to read, without creating one."""
    from repowise.core.persistence.database import has_db_store

    return has_db_store(repo_path)


async def load_stored_git_meta(
    repo_path: Any, *, log: LogFn | None = None
) -> dict[str, dict] | None:
    """Read the persisted per-file git fields the dead-code analyzer scores on.

    Returns ``None`` when the store could not be read, and a mapping (possibly
    an empty one) when it could. The caller has to tell those apart: an empty
    mapping is a repository whose ``git_metadata`` genuinely holds nothing,
    which scores exactly the way a full index would score it, whereas a failed
    read means this run knows less than a full index does and must not
    overwrite what a full index wrote.

    Not every indexed file has a row even on a healthy repository — ``git
    metadata`` covers what ``index_repo`` produced, which excludes skipped
    paths — so a *missing file* is not evidence of a failure and a coverage
    count cannot stand in for one.
    """
    log = log or _noop_log
    # Never create the store as a side effect of reading it. A repo whose
    # wiki.db was deleted to force a rebuild would otherwise be handed an
    # empty one here, and an empty database reads as "indexed" downstream.
    # Same guard, and the same reason, as the head-commit stamper. A
    # configured database counts as a store: the local file is absent under
    # one by design (issue #2406).
    if not _has_store(repo_path):
        log("[yellow]No store to read git metadata from; dead-code scope narrowed[/yellow]")
        return None
    try:
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_dead_code_git_fields,
            get_session,
        )
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.database import resolve_db_url

        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    # The persist path resolves the repository with an upsert,
                    # so a miss here means this run would be writing against a
                    # row that does not exist yet. Unknown, not empty.
                    log(
                        f"[yellow]No stored repository for {repo_path}; "
                        "dead-code scope narrowed[/yellow]"
                    )
                    return None
                return await get_dead_code_git_fields(session, repo.id)
        finally:
            await engine.dispose()
    except Exception as exc:
        log(f"[yellow]Stored git metadata unavailable for dead-code scoring: {exc}[/yellow]")
        return None


async def load_stored_git_rows(
    repo_path: Any, paths: list[str] | None
) -> dict[str, dict[str, Any]] | None:
    """The whole stored git rows of *paths* (``None``: every file's); ``None`` when unreadable."""
    from repowise.core.pipeline.resume.rehydrate import stored_git_meta_for

    return await _read_git(
        repo_path, lambda session, repo: stored_git_meta_for(session, repo, paths)
    )


async def _read_git(
    repo_path: Any, read: Callable[[Any, str], Awaitable[_Read]]
) -> _Read | None:
    """What *read* finds for the repository in its store; ``None`` when unreadable."""
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.database import resolve_db_url

    if not _has_store(repo_path):
        return None
    engine = create_engine(resolve_db_url(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            return None if repo is None else await read(session, repo.id)
    except (SQLAlchemyError, OSError):
        return None
    finally:
        await engine.dispose()


def _removed_paths(file_diffs: Iterable[Any] | None) -> set[str]:
    return {
        path
        for fd in file_diffs or []
        for path in (
            fd.path if fd.status == "deleted" else None,
            getattr(fd, "old_path", None) if fd.status == "renamed" else None,
        )
        if path
    }


def gone_files(file_diffs: Iterable[Any] | None, parsed_files: Iterable[Any] | None) -> set[str]:
    """Paths this range deleted or renamed away, without one that this run parsed again."""
    return _removed_paths(file_diffs) - {pf.file_info.path for pf in parsed_files or []}


def gone_git_paths(repo_path: Any, file_diffs: Iterable[Any] | None) -> set[str]:
    """Paths this range deleted or renamed away that are gone from disk and git."""
    from repowise.core.pipeline.persist import _FileLiveness

    removed = _removed_paths(file_diffs)
    if not repo_path or not removed:
        return set()
    liveness = _FileLiveness(repo_path)
    return {path for path in removed if not liveness.is_live(path)}


async def request_folder_rewalk(repo_path: Any, state: MutableMapping[str, Any]) -> None:
    """Have this update read git again when a subfolder's stored rows carry the repository's paths.

    New rows are keyed by the index's paths. Beside them the old ones would stay for
    every file the update does not touch, so *state* says the history is stale.
    """
    from repowise.core.ingestion.git_indexer import (
        GIT_HISTORY_FOLDER_REWALK,
        GIT_HISTORY_VERSION_KEY,
    )
    from repowise.core.ingestion.git_indexer.index_paths import folder_prefix
    from repowise.core.pipeline.persist.git import git_rows_keyed_by_root

    if not folder_prefix(repo_path):
        return

    async def keyed_by_root(session: Any, repo_id: str) -> bool:
        return await git_rows_keyed_by_root(session, repo_id, repo_path)

    # Rows that cannot be read may be old ones.
    if await _read_git(repo_path, keyed_by_root) is not False:
        state[GIT_HISTORY_VERSION_KEY] = GIT_HISTORY_FOLDER_REWALK


async def rank_fresh_git_rows(
    repo_path: Any,
    fresh: Mapping[str, dict],
    git_decay_map: MutableMapping[str, dict],
    file_diffs: Iterable[Any],
) -> None:
    """Give the *fresh* rows the hotspot flag and percentiles the store will give them.

    An update reads the history of its changed files only, and a rank needs every
    file's: the others come from the store, aged by *git_decay_map*, without the
    files *file_diffs* removed, as ``persist_git_refresh`` ranks them later. An idle
    file whose hotspot flag moves gets the new one in its *git_decay_map* row. Raises
    when the store cannot be read.
    """
    from repowise.core.ingestion.git_indexer import compute_percentiles
    from repowise.core.persistence.crud import get_ranked_git_fields

    if not (fresh or git_decay_map):
        return
    stored = await _read_git(repo_path, get_ranked_git_fields)
    if stored is None:
        raise LookupError("the stored git history is unreadable")
    idle = {
        path: {**row, **git_decay_map.get(path, {}), "file_path": path, "is_hotspot": False}
        for path, row in stored.items()
        if path not in fresh
    }
    gone = gone_git_paths(repo_path, file_diffs)
    compute_percentiles([row for path, row in {**idle, **fresh}.items() if path not in gone])
    for path, row in idle.items():
        if path not in gone and row["is_hotspot"] != bool(stored[path]["is_hotspot"]):
            git_decay_map.setdefault(path, {"file_path": path})["is_hotspot"] = row["is_hotspot"]


def as_full_index_git_rows(
    repo_path: Any,
    rows: Mapping[str, dict],
    fresh: Collection[str],
    git_decay_map: Mapping[str, dict],
    exclude_patterns: list[str] | None,
) -> dict[str, dict]:
    """*rows* as a full index has them: this run's for the *fresh* paths, stored for the rest.

    An update indexes git for its changed files only, and the store still holds the
    rows of files removed or excluded since.
    *git_decay_map* holds what this run found of the idle files, whose commits leave
    the 90 days unseen. Hotspots are ranked again over all of them.
    """
    from repowise.core.ingestion.git_indexer import GitIndexer, compute_percentiles

    indexed = GitIndexer(repo_path, exclude_patterns=exclude_patterns).with_row(
        rows.keys() - set(fresh)
    )
    # Copies: the caller's rows are stored after this.
    out = {
        path: {**meta, **git_decay_map.get(path, {}), "file_path": path, "is_hotspot": False}
        for path, meta in rows.items()
        if path in fresh or path in indexed
    }
    compute_percentiles(list(out.values()))
    return out


async def load_stored_performance_callers(
    repo_path: Any,
    changed_paths: set[str],
    *,
    log: LogFn | None = None,
) -> set[str] | None:
    """Load callers whose persisted performance paths touched changed files.

    The current graph cannot retain an edge to a deleted or renamed symbol.
    One bounded store read supplies that old-side reverse evidence so partial
    analysis can remove stale caller findings. ``None`` means the store was
    unavailable and therefore must not widen authoritative persistence scope.
    """
    log = log or _noop_log
    if not changed_paths:
        return set()
    if not _has_store(repo_path):
        return None
    try:
        import json

        from sqlalchemy import select

        from repowise.core.persistence import create_engine, get_session
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.database import (
            create_session_factory,
            resolve_db_url,
        )
        from repowise.core.persistence.models import HealthFinding

        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return None
                rows = (
                    await session.execute(
                        select(HealthFinding.file_path, HealthFinding.details_json).where(
                            HealthFinding.repository_id == repo.id,
                            HealthFinding.status == "open",
                            HealthFinding.dimension == "performance",
                        )
                    )
                ).all()
        finally:
            await engine.dispose()
        callers: set[str] = set()
        for file_path, details_json in rows:
            try:
                path = json.loads(details_json or "{}").get("path", ())
            except (TypeError, ValueError, AttributeError):
                continue
            if any(
                isinstance(node, str) and file_of_symbol(node) in changed_paths for node in path
            ):
                callers.add(file_path)
        return callers
    except Exception as exc:
        log(f"[yellow]Stored performance callers unavailable: {exc}[/yellow]")
        return None


async def _stored_nearest_tests(
    session: Any, repo_id: str
) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    """By file: the nearest test of each function that untested could be a finding, and
    those never mapped. A function too small for one is in neither."""
    from sqlalchemy import select

    from repowise.core.analysis.function_test_map import MappedTest, decode_tests
    from repowise.core.analysis.health.crap import CRAP_THRESHOLD, crap_score
    from repowise.core.ingestion.symbol_identity import file_of_symbol
    from repowise.core.persistence.models import FunctionFact

    nearest: dict[str, dict[str, Any]] = {}
    unmapped: dict[str, set[str]] = {}
    rows = await session.execute(
        select(FunctionFact.symbol_id, FunctionFact.ccn, FunctionFact.tests_json).where(
            FunctionFact.repository_id == repo_id
        )
    )
    for symbol, ccn, tests_json in rows:
        if ccn is not None and crap_score(ccn, 0.0) < CRAP_THRESHOLD:
            continue
        path, tests = file_of_symbol(symbol), decode_tests(tests_json)
        if tests_json is None:
            unmapped.setdefault(path, set()).add(symbol)
        elif tests is None:  # unreadable, so it equals no answer of now
            nearest.setdefault(path, {})[symbol] = MappedTest("", -1)
        else:
            nearest.setdefault(path, {})[symbol] = tests[0] if tests else None
    return nearest, unmapped


async def load_stored_file_signals(
    repo_path: Any, *, log: LogFn | None = None
) -> dict[str, Any] | None:
    """Each file's :class:`~.neighbours.StoredFile`; ``None`` when unreadable."""
    log = log or _noop_log
    if not _has_store(repo_path):
        return None
    try:
        from sqlalchemy import select

        from repowise.core.analysis.health.neighbours import (
            CLONE_MARKERS,
            DRY_VIOLATION,
            GATED_MARKERS,
            NAMED_TEST_MARKERS,
            ORACLE_MARKERS,
            StoredFile,
        )
        from repowise.core.analysis.health.perf.ranking import RANKED_MARKERS
        from repowise.core.analysis.health.refactoring.extract_class import CLASS_MARKERS
        from repowise.core.analysis.health.refactoring.graph_reads import GRAPH_PLANS
        from repowise.core.analysis.health.rows import detail_map
        from repowise.core.persistence import create_engine, create_session_factory, get_session
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.database import resolve_db_url
        from repowise.core.persistence.models import (
            HealthFileMetric,
            HealthFinding,
            RefactoringSuggestion,
        )

        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return None
                rows = await session.execute(
                    select(
                        HealthFinding.file_path,
                        HealthFinding.biomarker_type,
                        HealthFinding.details_json,
                        HealthFinding.line_start,
                        HealthFinding.line_end,
                        HealthFinding.status,
                        HealthFinding.updated_at,
                    ).where(
                        HealthFinding.repository_id == repo.id,
                        HealthFinding.biomarker_type.in_(
                            CLONE_MARKERS
                            | GATED_MARKERS
                            | RANKED_MARKERS
                            | NAMED_TEST_MARKERS
                            | ORACLE_MARKERS
                        ),
                        # Marked as fixed: finding it again reopens it.
                        HealthFinding.status != "resolved",
                    )
                )
                dry: dict[str, tuple[dict[str, Any], bool]] = {}
                partners: dict[str, set[str]] = {}
                gated: dict[str, dict[str, tuple[dict[str, Any], ...]]] = {}
                ranked: set[str] = set()
                silent: set[str] = set()
                named: dict[str, dict[tuple[int | None, int | None], str | None]] = {}
                # The open row last, then the latest: it says what stands now.
                for row in sorted(rows, key=lambda row: (row.status == "open", row.updated_at)):
                    details = detail_map(row)
                    if row.biomarker_type in ORACLE_MARKERS:
                        silent.add(row.file_path)
                        continue
                    if row.biomarker_type in NAMED_TEST_MARKERS:
                        for action in filter(None, details.get("actions") or ()):
                            if row.status == "open" and action.get("kind") == "add-tests":
                                lines = (row.line_start, row.line_end)
                                named.setdefault(row.file_path, {})[lines] = action.get("target_test")
                        continue
                    if row.biomarker_type in RANKED_MARKERS:
                        if row.status == "open":
                            ranked.add(row.file_path)
                        continue
                    if row.biomarker_type in GATED_MARKERS:
                        if row.status == "open":
                            held = gated.setdefault(row.file_path, {})
                            held[row.biomarker_type] = (*held.get(row.biomarker_type, ()), details)
                        continue
                    if row.biomarker_type != DRY_VIOLATION.name:
                        # A triaged row outlives its clone, and would name a file long gone.
                        if row.status == "open" and (partner := details.get("partner_file")):
                            partners.setdefault(row.file_path, set()).add(partner)
                        continue
                    lines = {"line_start": row.line_start, "line_end": row.line_end}
                    dry[row.file_path] = ({**details, **lines}, row.status != "open")
                nearest, unmapped = await _stored_nearest_tests(session, repo.id)
                planned = set(
                    await session.scalars(
                        select(RefactoringSuggestion.file_path).where(
                            RefactoringSuggestion.repository_id == repo.id,
                            RefactoringSuggestion.refactoring_type.in_(GRAPH_PLANS),
                            RefactoringSuggestion.status.in_(("open", "acknowledged")),
                        )
                    )
                )
                planned |= set(
                    await session.scalars(
                        select(HealthFinding.file_path).where(
                            HealthFinding.repository_id == repo.id,
                            HealthFinding.biomarker_type.in_(CLASS_MARKERS),
                        )
                    )
                )
                files = await session.execute(
                    select(
                        HealthFileMetric.file_path,
                        HealthFileMetric.has_test_file,
                        HealthFileMetric.duplication_pct,
                        HealthFileMetric.line_coverage_pct,
                        HealthFileMetric.branch_coverage_pct,
                        HealthFileMetric.nloc,
                    ).where(HealthFileMetric.repository_id == repo.id)
                )
                return {
                    path: StoredFile(
                        bool(tested),
                        pct,
                        *dry.get(path, (None, False)),
                        frozenset(partners.get(path, ())),
                        gated.get(path, {}),
                        path in ranked,
                        nearest.get(path, {}),
                        frozenset(unmapped.get(path, ())),
                        (lines, branches),
                        named.get(path, {}),
                        path in silent,
                        nloc=nloc or 0,
                        graph_planned=path in planned,
                    )
                    for path, tested, pct, lines, branches, nloc in files
                }
        finally:
            await engine.dispose()
    except Exception as exc:
        log(f"[yellow]Stored file signals unavailable: {exc}[/yellow]")
        return None


async def load_stored_model_reads(
    repo_path: Any, *, log: LogFn | None = None
) -> dict[str, Any] | None:
    """What each file's loops asked of the models when its stored findings were judged
    (:mod:`~repowise.core.analysis.health.perf.model_reads`). ``None`` when unknown."""
    if not _has_store(repo_path):
        return None
    try:
        from repowise.core.persistence import create_engine, create_session_factory, get_session
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.crud.analysis.health import load_model_reads
        from repowise.core.persistence.database import resolve_db_url

        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                return None if repo is None else await load_model_reads(session, repo.id)
        finally:
            await engine.dispose()
    except Exception as exc:
        (log or _noop_log)(f"[yellow]Stored model reads unavailable: {exc}[/yellow]")
        return None


async def load_unanswered_doc_names(
    repo_path: Any, *, log: LogFn | None = None
) -> dict[str, int] | None:
    """The names in documents the last run could not look up, for this one to ask
    again (``crud.unanswered_doc_names``). ``None`` when the store cannot be read."""
    if not _has_store(repo_path):
        return {}
    try:
        from repowise.core.persistence import create_engine, create_session_factory, get_session
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.crud.repository import unanswered_doc_names
        from repowise.core.persistence.database import resolve_db_url

        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                return unanswered_doc_names(await get_repository_by_path(session, str(repo_path)))
        finally:
            await engine.dispose()
    except Exception as exc:
        (log or _noop_log)(f"[yellow]Stored document names unavailable: {exc}[/yellow]")
        return None


async def load_function_commits(repo_path: Any, paths: list[str]) -> dict[str, list]:
    """The stored commit sets of each function of *paths* (``crud.get_function_commit_shas``).
    Raises when the store cannot be read: no commits would read as no shared history."""
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_function_commit_shas, get_repository_by_path
    from repowise.core.persistence.database import resolve_db_url

    engine = create_engine(resolve_db_url(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            return await get_function_commit_shas(session, repo.id, file_paths=paths)
    finally:
        await engine.dispose()


async def load_stored_function_mod_p80(repo_path: Any, *, log: LogFn | None = None) -> int | None:
    """Load the repo-wide p80 of per-function modification counts
    (``crud.get_repo_function_mod_p80``).

    The incremental health pass scores the changed files against it rather than
    against the percentile of those files alone; the history refresh judges them
    again once their counts are in.

    Returns ``None`` when the store is unreadable, the repository row is
    missing, or the index has no function changes (ESSENTIAL tier, or a repo that
    has never been fully indexed): callers fall back to the walked-set computation.
    """
    log = log or _noop_log
    if not _has_store(repo_path):
        return None
    try:
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
        )
        from repowise.core.persistence.crud import (
            get_repo_function_mod_p80,
            get_repository_by_path,
        )
        from repowise.core.persistence.database import resolve_db_url

        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return None
                return await get_repo_function_mod_p80(session, repo.id)
        finally:
            await engine.dispose()
    except Exception as exc:
        log(f"[yellow]Stored function-mod percentile unavailable: {exc}[/yellow]")
        return None


async def load_stored_coverage_map(
    repo_path: Any,
    *,
    indexed: Collection[str] | None = None,
    added: bool = False,
    log: LogFn | None = None,
) -> tuple[dict[str, dict] | None, frozenset[str]]:
    """Load the persisted coverage map for health scoring on an incremental run.

    Returns the map and the files whose rows a newer report just replaced.

    The incremental health pass re-scores changed files only, but if it builds
    its ``HealthAnalyzer`` without a ``coverage_map`` every re-analyzed file is
    scored as if no coverage had ever been ingested — and the partial-health
    writer then overwrites the stored ``line_coverage_pct`` with ``None`` for
    exactly the files that just changed, eroding coverage one file per update
    (issue #1739).

    The map is ``{path: coverage-dict}``, made by reloading the persisted ``CoverageFile``
    rows, mirroring ``coverage_for_rescore`` in :mod:`.rescore`. A report
    :func:`coverage_reports_to_reread` names is read and stored first, so the
    rows describe the newest report. Empty dict when no coverage is stored or the
    repository row is missing; ``None`` when the store is unreadable, which says
    nothing about any file.

    *indexed* are this run's files, which a report is mapped onto: a file of this
    run has no stored row yet, a deleted one still has. *added* says that some are new.
    """
    log = log or _noop_log

    if not _has_store(repo_path):
        return {}, frozenset()
    try:
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
        )
        from repowise.core.persistence.crud import (
            get_repository_by_path,
            load_coverage_map,
        )
        from repowise.core.persistence.database import resolve_db_url

        engine = create_engine(resolve_db_url(repo_path))
        factory = create_session_factory(engine)
        try:
            moved = await _refresh_from_newer_reports(
                factory, Path(repo_path), log, indexed=indexed, added=added
            )
            async with get_session(factory) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return {}, frozenset()
                coverage_map = await load_coverage_map(session, repo.id)
        finally:
            await engine.dispose()
        return coverage_map, moved
    except Exception as exc:
        log(f"[yellow]Stored coverage unavailable: {exc}[/yellow]")
        return None, frozenset()


async def coverage_reports_to_reread(
    session: Any, repo_id: str, repo_path: Path, cfg: Any, *, added: bool = False
) -> dict[Path, str | None] | None:
    """The reports an update re-reads, each with its prefix; ``None`` keeps the stored rows.

    *cfg* is the repo's ``CoverageConfig``. The decision is its ``reingest``: a
    report written after the last ingest by default, every update or never
    when ``coverage.reingest_on_update`` says so. With files *added*, also a report
    that named files the index did not have. An empty dict is a forced
    re-read that found no report. Without ``paths`` or discovery there is
    nothing to re-read. By default only ``watched_reports`` are stat-ed; the
    discovery walk runs only for a re-read that is due.
    """
    from repowise.core.persistence.crud.analysis import load_newest_ingest

    if cfg.reingest_on_update is False or not (cfg.paths or cfg.auto_discover):
        return None
    if cfg.reingest_on_update is None:
        watched = cfg.watched_reports(repo_path)
        if not watched:
            return None
        newest = await load_newest_ingest(session, repo_id)
        last_ingest = newest.ingested_at if newest is not None else None
        unmapped = added and newest is not None and newest.unmatched_path_count
        if not unmapped and not cfg.reingest(_newest_mtime(watched), last_ingest):
            return None
    return cfg.reports(repo_path)


def _newest_mtime(reports: Any) -> float | None:
    """The newest modification time among *reports*, ``None`` when none can be read."""
    times = []
    for path in reports:
        try:
            times.append(Path(path).stat().st_mtime)
        except OSError:
            continue
    return max(times, default=None)


async def _refresh_from_newer_reports(
    factory: Any,
    repo_path: Path,
    log: LogFn,
    *,
    indexed: Collection[str] | None,
    added: bool,
) -> frozenset[str]:
    """Store the reports :func:`coverage_reports_to_reread` names as the coverage.
    Returns the files whose coverage is another now.

    Its own session, so a report that fails to read rolls back only this write
    and the stored rows still load. Nothing is written before anything is
    indexed: with no indexed files every report would read as unmapped.
    """
    from repowise.core.analysis.health.coverage import (
        CoverageConfig,
        build_coverage_map,
        measurement_commit,
    )
    from repowise.core.persistence import get_session
    from repowise.core.persistence.crud import (
        get_health_metrics,
        get_repository_by_path,
        load_coverage_map,
        save_coverage_files,
    )
    from repowise.core.repo_config import load_repo_config
    from repowise.core.workspace.update import get_head_commit

    try:
        cfg = CoverageConfig.from_repo_config(load_repo_config(repo_path))
        async with get_session(factory) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return frozenset()
            reports = await coverage_reports_to_reread(
                session, repo.id, repo_path, cfg, added=added
            )
            if not reports:
                return frozenset()
            keys = (
                set(indexed)
                if indexed is not None
                else {m.file_path for m in await get_health_metrics(session, repo.id)}
            )
            if not keys:
                return frozenset()
            was = await load_coverage_map(session, repo.id)
            resolved, errors = build_coverage_map(
                repo_path,
                list(reports),
                keys,
                coverage_format=cfg.format,
                strip_prefix=cfg.strip_prefix,
                path_prefix=cfg.path_prefix,
                report_prefixes=reports,
                ignore=cfg.ignore,
            )
            # Not one that parsed to nothing: the next update tries this one again.
            for path, note in errors:
                if note.startswith("could not read"):
                    raise OSError(f"{path.name}: {note}")
            # Live HEAD only when the report was written since the last commit;
            # otherwise the commit that was HEAD when the report ran (#3901, #5744).
            await save_coverage_files(
                session,
                repo.id,
                resolved.files,
                source_format=resolved.source_format or "lcov",
                ingested_commit_sha=measurement_commit(
                    repo_path,
                    resolved.measured_at,
                    get_head_commit(repo_path),
                ),
                provenance=resolved.provenance,
            )
            now = await load_coverage_map(session, repo.id)
        log(f"Re-read coverage from {len(reports)} report(s): {len(resolved.files)} file(s) stored")
        if stale := resolved.alignment.warning():
            log(f"[yellow]{stale}[/yellow]")
        return frozenset(path for path in was.keys() | now.keys() if was.get(path) != now.get(path))
    except Exception as exc:
        log(f"[yellow]Coverage re-read skipped: {exc}[/yellow]")
        return frozenset()
