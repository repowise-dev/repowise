"""The workspace briefing of a checkout: its members' indexes read, its text kept.

What the briefing says is :mod:`.briefing`; this reads each member's own
``wiki.db`` and the stored workspace artifacts for it, and keeps the model's
text in ``.repowise-workspace/briefings.json``. That text was paid for, so it is
not in ``workspace.db``, which is derived and rebuilt.

A read never writes to a member's index or migrates it: a member that cannot be
read as it stands is named in ``unread``. A request waits on no model unless its
caller does; missing text is written by a background task, one per workspace at
a time.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import structlog

from repowise.core.changes.briefing import (
    SINCE,
    WINDOW_DAYS,
    Window,
    index_running,
    prose_held,
    prose_wanted,
    resolve_window,
    window_rows,
)
from repowise.core.single_flight import SingleFlight
from repowise.core.utc import as_utc

from .briefing import (
    PROMPT_VERSION,
    RepoChanges,
    RepoLink,
    WorkspaceBriefing,
    WorkspaceText,
    build_briefing,
    format_cursor,
    linked_files,
    parse_cursor,
    prose_from,
    repo_links,
    served,
    workspace_changes,
)
from .config import WORKSPACE_DATA_DIR, WorkspaceConfig

logger = structlog.get_logger(__name__)

T = TypeVar("T")

BRIEFINGS_FILENAME = "briefings.json"
#: Texts kept of each part; the oldest goes first.
KEPT = 20
#: Built briefings held in this process, for pages that poll while text is written.
BUILT = 16
PURPOSE_SENTENCES = 2


@dataclass(frozen=True, slots=True)
class Request:
    """What a surface asks for; ``ValueError`` when it does not fit together."""

    window: str = "7d"
    #: The start of a ``since`` window, for repositories *after* does not name.
    since: datetime | None = None
    #: A ``since`` window's cursor (``window.cursor`` of an earlier briefing).
    after: str | None = None

    def __post_init__(self) -> None:
        if self.window not in (*WINDOW_DAYS, SINCE):
            raise ValueError(f"window must be one of {[*WINDOW_DAYS, SINCE]}")
        if (self.since is None) == (self.window == SINCE):
            raise ValueError("a since window needs since, and since needs window=since")
        if self.after is not None:
            if self.window != SINCE:
                raise ValueError("a cursor needs a since window")
            parse_cursor(self.after)


# -- reading the members ------------------------------------------------------------


@dataclass(slots=True)
class _Member:
    """One readable member, its index open for the length of a build."""

    alias: str
    engine: Any
    sessions: Any
    repo_id: str
    purpose: str
    #: ``None`` when it has no changes.
    window: Window | None


async def _or_none(read: Awaitable[T]) -> T | None:
    """*read*, or ``None`` when the index could not be read as it stands. An
    older schema is found out by reading: most lack a table no briefing needs."""
    from sqlalchemy.exc import SQLAlchemyError

    try:
        return await read
    except (SQLAlchemyError, OSError) as exc:
        logger.debug("workspace_briefing_member_unread", error=f"{type(exc).__name__}: {exc}")
        return None


async def _open(alias: str, root: Path, req: Request, after: str | None) -> _Member | None:
    from repowise.core.generation.editor_files.fetcher import overview_lead
    from repowise.core.persistence.crud import list_pages

    from .registry import open_repo_db, repo_db_path
    from .repo_index import checkout_repository

    if not repo_db_path(root).is_file():
        return None
    engine, sessions = await open_repo_db(root, init=False)
    member = None
    try:
        async with sessions() as session:
            if (repo := await checkout_repository(session, root)) is None:
                return None
            pages = await list_pages(session, repo.id, page_type="repo_overview", limit=1)
            member = _Member(
                alias=alias,
                engine=engine,
                sessions=sessions,
                repo_id=repo.id,
                purpose=overview_lead(pages[0], PURPOSE_SENTENCES) if pages else "",
                window=await resolve_window(session, repo.id, req.window, req.since, after),
            )
        return member
    finally:
        if member is None:
            await engine.dispose()


def _from_common_start(members: Sequence[_Member], req: Request) -> None:
    """Count a ``7d``/``30d`` window back from the workspace's newest change, so
    a repository idle for a year does not show its last week of work as new."""
    if req.window == SINCE:
        return
    windows = [m.window for m in members if m.window]
    newest = max((w.anchor for w in windows if w.anchor), default=None)
    if newest is None:
        return
    start = newest - timedelta(days=WINDOW_DAYS[req.window])
    for m in members:
        if m.window:
            m.window = replace(m.window, since=start)


async def _changes(member: _Member, linked: set[str]) -> RepoChanges:
    from repowise.core.changes.summary import summaries_for

    if member.window is None:
        return RepoChanges(member.alias, member.purpose)
    async with member.sessions() as session:
        rows = await window_rows(session, member.repo_id, member.window)
        summaries = await summaries_for(session, member.repo_id, [r.head_sha for r in rows])
    return RepoChanges(
        member.alias,
        member.purpose,
        workspace_changes(rows, summaries, linked),
        history_from=_iso(member.window.history_from),
    )


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _window_facts(
    windows: Mapping[str, Window], req: Request, seen: Mapping[str, str]
) -> dict[str, Any]:
    """The window as readers are told it. A repository without a cursor of its
    own now keeps the one the reader sent, so its changes are not skipped later."""
    cursors = {alias: w.cursor for alias, w in windows.items() if w.cursor}
    return {
        "kind": req.window,
        "since": _iso(as_utc(req.since) or min((w.since for w in windows.values()), default=None)),
        "until": _iso(max((w.anchor for w in windows.values() if w.anchor), default=None)),
        "cursor": format_cursor({**seen, **cursors}),
        "history_reset": any(w.history_reset for w in windows.values()),
    }


def _artifacts(root: Path, roots: Mapping[str, Path]) -> tuple[list[RepoLink], dict[str, set[str]]]:
    from .contracts import load_contract_store
    from .system_graph import load_system_graph

    # The stored graph may still name a member removed since.
    links = [
        ln
        for ln in repo_links(load_system_graph(root))
        if ln.source in roots and ln.target in roots
    ]
    return links, linked_files(load_contract_store(root))


async def _read(root: Path, roots: Mapping[str, Path], req: Request) -> WorkspaceBriefing:
    seen = {a: c for a, c in parse_cursor(req.after).items() if a in roots} if req.after else {}
    (links, linked), opened = await asyncio.gather(
        asyncio.to_thread(_artifacts, root, roots),
        asyncio.gather(
            *(_or_none(_open(alias, path, req, seen.get(alias))) for alias, path in roots.items())
        ),
    )
    members = [m for m in opened if m]
    try:
        _from_common_start(members, req)
        read = await asyncio.gather(
            *(_or_none(_changes(m, linked.get(m.alias, set()))) for m in members)
        )
    finally:
        await asyncio.gather(*(m.engine.dispose() for m in members))
    repos = [r for r in read if r]
    names = {r.alias for r in repos}
    windows = {m.alias: m.window for m in members if m.window and m.alias in names}
    return build_briefing(
        repos, links, _window_facts(windows, req, seen), [a for a in roots if a not in names]
    )


#: The last briefings built, by workspace and request, each with the stamp of
#: what it was read from.
_BUILT: dict[tuple[Path, Request], tuple[tuple[str, ...], WorkspaceBriefing]] = {}


def _stamp(root: Path, roots: Mapping[str, Path]) -> tuple[str, ...]:
    """What moves when a member's index, the member list or a read artifact does."""
    from .contracts import contract_store_path
    from .registry import repo_db_path
    from .repo_stats import db_stamp
    from .system_graph import SYSTEM_GRAPH_FILENAME

    files = [contract_store_path(root), root / WORKSPACE_DATA_DIR / SYSTEM_GRAPH_FILENAME]
    files += [repo_db_path(path) for path in roots.values()]
    return (*roots, *map(db_stamp, files))


async def _built(root: Path, roots: Mapping[str, Path], req: Request) -> WorkspaceBriefing:
    stamp = await asyncio.to_thread(_stamp, root, roots)
    hit = _BUILT.pop((root, req), None)
    if hit is None or hit[0] != stamp:
        # Stamped before the read: a write that lands during it is read next time.
        hit = (stamp, await _read(root, roots, req))
    _BUILT[(root, req)] = hit
    while len(_BUILT) > BUILT:
        del _BUILT[next(iter(_BUILT))]
    return hit[1]


# -- the kept text ------------------------------------------------------------------


def _briefings_path(root: Path) -> Path:
    return root / WORKSPACE_DATA_DIR / BRIEFINGS_FILENAME


def _load(root: Path) -> dict[str, dict[str, Any]]:
    """``{"overviews": {key: text}, "windows": {key: items}}``, newest last; empty
    for a file that is missing, corrupt or of another prompt."""
    try:
        data = json.loads(_briefings_path(root).read_text(encoding="utf-8"))
        if data["version"] != PROMPT_VERSION:
            raise ValueError("another prompt version")
        return {
            "overviews": {k: v for k, v in data["overviews"].items() if isinstance(v, str)},
            "windows": {k: v for k, v in data["windows"].items() if isinstance(v, list)},
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"overviews": {}, "windows": {}}


def _kept(root: Path, built: WorkspaceBriefing) -> WorkspaceText:
    data = _load(root)
    return WorkspaceText(data["overviews"].get(built.overview_key), data["windows"].get(built.key))


def _keep(root: Path, built: WorkspaceBriefing, text: WorkspaceText) -> None:
    from repowise.core.fsutils import atomic_write_text

    data = _load(root)
    for part, key, value in (
        ("overviews", built.overview_key, text.overview),
        ("windows", built.key, text.changed),
    ):
        if value is not None:
            data[part].pop(key, None)
            data[part][key] = value
            data[part] = dict(list(data[part].items())[-KEPT:])
    path = _briefings_path(root)
    path.parent.mkdir(exist_ok=True)
    atomic_write_text(path, json.dumps({"version": PROMPT_VERSION, **data}, ensure_ascii=False))


# -- one request --------------------------------------------------------------------

_RUNS: SingleFlight[WorkspaceText] = SingleFlight("workspace_briefing_task_failed")
#: One write per workspace at a time: a second window waits, and finds the
#: overview the first one paid for.
_WRITING: dict[Path, asyncio.Lock] = {}


def _run_key(root: Path, built: WorkspaceBriefing) -> tuple[str, ...]:
    return (str(root), built.overview_key, built.key)


async def _write(root: Path, primary: Path, built: WorkspaceBriefing) -> WorkspaceText | None:
    """The kept text completed by one model call, and kept."""
    async with _WRITING.setdefault(root, asyncio.Lock()):
        kept = await asyncio.to_thread(_kept, root, built)
        try:
            text = await _ask(primary, built, kept)
            if text is not None and text != kept:
                await asyncio.to_thread(_keep, root, built, text)
        except Exception:
            _RUNS.failed(_run_key(root, built))
            raise
        if text is None:
            _RUNS.failed(_run_key(root, built))
        return text


async def _ask(
    primary: Path, built: WorkspaceBriefing, kept: WorkspaceText
) -> WorkspaceText | None:
    """The call through the primary repository's model, its spend recorded there."""
    from repowise.core.changes.summary import build_provider
    from repowise.core.generation.cost_tracker import CostTracker

    from .registry import open_repo_db
    from .repo_index import checkout_repository

    if not any(built.missing(kept)):
        return kept
    engine, sessions = await open_repo_db(primary, init=False)
    try:
        async with sessions() as session:
            repo = await checkout_repository(session, primary)
        if repo is None:
            return None
        provider = build_provider(primary, CostTracker(session_factory=sessions, repo_id=repo.id))
        return await prose_from(provider, built, kept) if provider is not None else None
    finally:
        await engine.dispose()


def _any(check: Callable[[Path], bool], roots: Mapping[str, Path]) -> bool:
    return any(check(path) for path in roots.values())


async def workspace_briefing(
    root: Path | str,
    ws_config: WorkspaceConfig,
    req: Request,
    *,
    wait: float | None = 0.0,
    prose: bool = True,
) -> dict[str, Any]:
    """The briefing for *req*, with the text that is ready.

    Text still to write is started as a task and waited for up to *wait*
    seconds (``None``: until done). ``prose_status`` is ``none`` (no links
    between the repositories, so nothing to write), ``ready``, ``writing``,
    ``off`` (no model, offline or switched off) or ``failed``. With *prose* off
    no text is read or written.
    """
    root = Path(root).resolve()
    roots = {r.alias: (root / r.path).resolve() for r in ws_config.repos}
    built = await _built(root, roots, req)
    text = await asyncio.to_thread(_kept, root, built) if prose else WorkspaceText()
    status = "none" if not built.linked else "ready" if prose else "off"
    if any(built.missing(text)) and prose:
        text, status = await _complete(root, ws_config, roots, built, text, wait)
    out = served(built, text, status)
    if await asyncio.to_thread(_any, index_running, roots):
        # Its store is mid-rewrite: a reader's place never moves past what it has not written.
        out["window"] = {**out["window"], "cursor": None}
    return out


async def _complete(
    root: Path,
    ws_config: WorkspaceConfig,
    roots: Mapping[str, Path],
    built: WorkspaceBriefing,
    kept: WorkspaceText,
    wait: float | None,
) -> tuple[WorkspaceText, str]:
    """``(text, status)`` of a briefing with text missing, its writing started when it may be."""
    entry = ws_config.get_primary()
    # An index that cannot be read has nowhere to record the spend.
    primary = roots[entry.alias] if entry and entry.alias not in built.facts["unread"] else None
    if primary is None or not await asyncio.to_thread(prose_wanted, primary):
        return kept, "off"
    if await asyncio.to_thread(_any, prose_held, roots):
        return kept, "writing"
    key = _run_key(root, built)
    if _RUNS.cooling(key):
        return kept, "failed"
    task = _RUNS.start(key, lambda: _write(root, primary, built))
    if not await _RUNS.waited(task, wait):
        return kept, "writing"
    text = _RUNS.result(task)
    return (text, "ready") if text else (kept, "failed")


__all__ = ["Request", "workspace_briefing"]
