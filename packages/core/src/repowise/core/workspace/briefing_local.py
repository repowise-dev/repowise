"""The workspace briefing of a checkout: its members' indexes read, its text kept.

What the briefing says is :mod:`.briefing`; this reads each member's own
``wiki.db`` and the stored workspace artifacts for it, and keeps the model's
text in ``.repowise-workspace/briefings.json``. That text was paid for, so it is
not in ``workspace.db``, which is derived and rebuilt.

Nothing is stored in a member's index and none is migrated (opening one may
switch it to SQLite's WAL mode, as every reader here does): a member that cannot
be read as it stands is named in ``unread``. A request waits on no model unless
its caller does; missing text is written by a background task, one per workspace
at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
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
from repowise.core.single_flight import RETRY_SECONDS, SingleFlight
from repowise.core.utc import as_utc

from .briefing import (
    PROMPT_VERSION,
    RepoChanges,
    RepoLink,
    WorkspaceBriefing,
    WorkspaceText,
    build_briefing,
    format_cursor,
    held_work,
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
#: Texts kept of each part (:data:`_PARTS`); the oldest goes first.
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
        as_utc(self.since)  # refuses a time UTC cannot hold


# -- reading the members ------------------------------------------------------------


@dataclass(slots=True)
class _Member:
    """One readable member, its index open for the length of a build."""

    alias: str
    sessions: Any
    repo_id: str
    purpose: str
    #: ``None`` when it has no changes.
    window: Window | None


#: When each member whose index is there but cannot be read was first found so.
#: By window kind too: one bad row is in the way of only the windows that hold it.
_UNREAD: dict[tuple[str, Path], float] = {}


async def _or_none(alias: str, root: Path, kind: str, read: Awaitable[T]) -> T | None:
    """*read*, or ``None`` when *alias*'s index could not be read as it stands:
    locked, damaged, of an older schema, or holding a value that does not parse.
    Any error is that member's own, never the workspace's."""
    try:
        return await read
    except Exception as exc:
        log = logger.debug if (kind, root) in _UNREAD else logger.warning
        log("workspace_briefing_member_unread", repo=alias, error=f"{type(exc).__name__}: {exc}")
        return None


async def _open(
    alias: str, root: Path, req: Request, after: str | None, engines: list[Any]
) -> _Member:
    """The member at *root*; its engine joins *engines*, which the caller closes."""
    from repowise.core.generation.editor_files.fetcher import overview_lead
    from repowise.core.persistence.crud import list_pages

    from .registry import open_repo_db
    from .repo_index import checkout_repository

    engine, sessions = await open_repo_db(root, init=False)
    engines.append(engine)
    async with sessions() as session:
        if (repo := await checkout_repository(session, root)) is None:
            raise LookupError("no repository in the index")
        pages = await list_pages(session, repo.id, page_type="repo_overview", limit=1)
        return _Member(
            alias=alias,
            sessions=sessions,
            repo_id=repo.id,
            purpose=overview_lead(pages[0], PURPOSE_SENTENCES) if pages else "",
            window=await resolve_window(session, repo.id, req.window, req.since, after),
        )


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


async def _read_changes(
    members: Sequence[_Member], roots: Mapping[str, Path], req: Request, linked: Mapping[str, set]
) -> list[RepoChanges]:
    """The changes of every member that reads. One that does not may have set the
    common start, so the others are read again without it."""
    _from_common_start(members, req)
    read = await asyncio.gather(
        *(
            _or_none(m.alias, roots[m.alias], req.window, _changes(m, linked.get(m.alias, set())))
            for m in members
        )
    )
    if all(read) or req.window == SINCE:
        return [r for r in read if r]
    return await _read_changes(
        [m for m, r in zip(members, read, strict=True) if r], roots, req, linked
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


def _indexed(roots: Mapping[str, Path]) -> dict[str, Path]:
    from .registry import repo_db_path

    return {alias: path for alias, path in roots.items() if repo_db_path(path).is_file()}


async def _read(root: Path, roots: Mapping[str, Path], req: Request) -> WorkspaceBriefing:
    seen = {a: c for a, c in parse_cursor(req.after).items() if a in roots} if req.after else {}
    indexed = _indexed(roots)
    engines: list[Any] = []  # filled as they open, so a cancelled read closes them too
    try:
        (links, linked), opened = await asyncio.gather(
            asyncio.to_thread(_artifacts, root, roots),
            asyncio.gather(
                *(
                    _or_none(a, p, req.window, _open(a, p, req, seen.get(a), engines))
                    for a, p in indexed.items()
                )
            ),
        )
        members = [m for m in opened if m]
        repos = await _read_changes(members, roots, req, linked)
    finally:
        await asyncio.gather(*(e.dispose() for e in engines))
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
        if _note_unread(roots, req.window, hit[1].facts["unread"]):
            return hit[1]  # a lock may pass without moving the stamp: read again next time
    _BUILT[(root, req)] = hit
    while len(_BUILT) > BUILT:
        del _BUILT[next(iter(_BUILT))]
    return hit[1]


def _note_unread(roots: Mapping[str, Path], kind: str, unread: Sequence[str]) -> bool:
    """Record which indexed members could not be read; whether there are any."""
    failed = {path for alias, path in _indexed(roots).items() if alias in unread}
    for path in roots.values():
        if path in failed:
            _UNREAD.setdefault((kind, path), time.monotonic())
        else:
            _UNREAD.pop((kind, path), None)
    return bool(failed)


def _may_come_back(roots: Mapping[str, Path], facts: Mapping[str, Any]) -> bool:
    """Whether a member these *facts* leave out became unreadable within
    :data:`RETRY_SECONDS`, or has been read since. Text written now would be paid
    for again once it reads; after that it is taken as gone, so one damaged index
    does not hold the text for ever."""
    kind, now = facts["window"]["kind"], time.monotonic()
    left_out = [path for alias, path in _indexed(roots).items() if alias in facts["unread"]]
    return any(now - _UNREAD.get((kind, path), now) < RETRY_SECONDS for path in left_out)


# -- the kept text ------------------------------------------------------------------

#: Windows are kept by the kind that paid for them, so one reader's many
#: ``since`` windows do not push out the text written for a standing one.
_WINDOWS = (*WINDOW_DAYS, SINCE)
_PARTS = ("overviews", *_WINDOWS)
_Texts = dict[str, dict[str, Any]]
#: Text paid for that the file did not take, served from here and written with
#: the next text, or on a read once :data:`RETRY_SECONDS` have passed.
_UNWRITTEN: dict[Path, _Texts] = {}


def _briefings_path(root: Path) -> Path:
    return root / WORKSPACE_DATA_DIR / BRIEFINGS_FILENAME


def _load(root: Path) -> _Texts:
    """The file's ``{part: {key: text}}``, newest last; empty when it is missing,
    corrupt or of another prompt. ``OSError`` when it is there and cannot be
    read: what it holds is unknown, not nothing."""
    path = _briefings_path(root)
    if not path.is_file():
        return {part: {} for part in _PARTS}
    try:
        data = json.loads(path.read_bytes())
        if data["version"] == PROMPT_VERSION:
            return {part: dict(data[part]) for part in _PARTS}
    except (ValueError, KeyError, TypeError, RecursionError):
        logger.debug("workspace_briefing_file_corrupt")
    return {part: {} for part in _PARTS}


def _with(texts: _Texts, newer: Mapping[str, Mapping[str, Any]]) -> _Texts:
    out = {}
    for part in _PARTS:
        new = newer.get(part, {})
        old = {k: v for k, v in texts.get(part, {}).items() if k not in new}
        out[part] = dict(list({**old, **new}.items())[-KEPT:])
    return out


def _kept(root: Path, built: WorkspaceBriefing) -> WorkspaceText:
    from repowise.core.changes.summary import plain_copy

    texts = _with(_load(root), _UNWRITTEN.get(root, {}))
    overview = texts["overviews"].get(built.overview_key)
    rows = next((texts[w][built.key] for w in _WINDOWS if built.key in texts[w]), None)
    changed = held_work(rows, built.refs) if isinstance(rows, list) else None
    if rows and not changed:  # nothing usable is left of it, which is not "nothing spanned"
        changed = None
    return WorkspaceText(plain_copy(overview) if isinstance(overview, str) else None, changed)


def _keep(root: Path, built: WorkspaceBriefing, text: WorkspaceText) -> None:
    new: _Texts = {}
    if text.overview is not None:
        new["overviews"] = {built.overview_key: text.overview}
    if text.changed is not None:
        new[built.facts["window"]["kind"]] = {built.key: text.changed}
    _save(root, new)


def _save(root: Path, new: _Texts) -> None:
    """Write *new* and what an earlier write left; what the file does not take waits."""
    from repowise.core.fsutils import atomic_write_text

    new = _with(_UNWRITTEN.get(root, {}), new)
    try:
        texts = {"version": PROMPT_VERSION, **_with(_load(root), new)}
        _briefings_path(root).parent.mkdir(exist_ok=True)
        atomic_write_text(_briefings_path(root), json.dumps(texts))
        _UNWRITTEN.pop(root, None)
    except OSError as exc:
        _UNWRITTEN[root] = new
        logger.warning("workspace_briefing_not_written", error=f"{type(exc).__name__}: {exc}")


# -- one request --------------------------------------------------------------------

_RUNS: SingleFlight[WorkspaceText] = SingleFlight("workspace_briefing_task_failed")
_WRITING: dict[tuple[Path, asyncio.AbstractEventLoop], asyncio.Lock] = {}


def _turn(root: Path) -> asyncio.Lock:
    """One write per workspace at a time: a second window waits, and finds the
    overview the first one paid for. A lock belongs to the loop it is used in.

    The limit: another process or loop has its own turn. Two that write at once
    may pay for the same text twice, or drop one text from the file."""
    for key in [k for k in _WRITING if k[1].is_closed()]:
        del _WRITING[key]
    return _WRITING.setdefault((root, asyncio.get_running_loop()), asyncio.Lock())


def _run_key(root: Path, built: WorkspaceBriefing) -> tuple[str, ...]:
    return (str(root), built.overview_key, built.key)


def _save_key(root: Path) -> tuple[str, ...]:
    return (str(root), "save")


async def _saved(root: Path, save: Callable[..., None], *args: Any) -> None:
    """Run *save* on a thread; text the file did not take waits before the next try."""
    await asyncio.to_thread(save, root, *args)
    if root in _UNWRITTEN:
        _RUNS.failed(_save_key(root))


async def _save_again(root: Path) -> None:
    async with _turn(root):
        await _saved(root, _save, {})


async def _write(
    root: Path, primary: Path, roots: Mapping[str, Path], built: WorkspaceBriefing
) -> WorkspaceText | None:
    """The kept text with what one model call adds, and kept."""
    async with _turn(root):
        try:
            # Unreadable raises: what is missing is unknown, so nothing is paid for.
            kept = await asyncio.to_thread(_kept, root, built)
            # Asked again here: an update may have begun while this waited its turn.
            if any(built.missing(kept)) and await asyncio.to_thread(_held, root, roots, built):
                return kept
            text = await _ask(primary, built, kept)
            if text is not None and text != kept:
                await _saved(root, _keep, built, text)
        except Exception:
            _RUNS.failed(_run_key(root, built))
            raise
        if text is None or any(built.missing(text)):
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


def _held(root: Path, roots: Mapping[str, Path], built: WorkspaceBriefing) -> bool:
    """Whether what the text is about may be moving: a member or the workspace is
    being updated, or a member's index may yet be read again."""
    from repowise.core.update_lock import read_workspace_update_lock

    return (
        read_workspace_update_lock(root) is not None
        or _any(prose_held, roots)
        or _may_come_back(roots, built.facts)
    )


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
    text = WorkspaceText()
    if prose:
        with contextlib.suppress(OSError):  # the write below reads it again, and pays for nothing
            text = await asyncio.to_thread(_kept, root, built)
        if root in _UNWRITTEN and not _RUNS.cooling(_save_key(root)):
            _RUNS.start(_save_key(root), lambda: _save_again(root))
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
    if entry is None or not await asyncio.to_thread(prose_wanted, roots[entry.alias]):
        return kept, "off"
    if await asyncio.to_thread(_held, root, roots, built):
        return kept, "writing"
    if entry.alias in built.facts["unread"]:  # nowhere to record the spend
        return kept, "off"
    primary = roots[entry.alias]
    key = _run_key(root, built)
    if _RUNS.cooling(key):
        return kept, "failed"
    task = _RUNS.start(key, lambda: _write(root, primary, roots, built))
    if not await _RUNS.waited(task, wait):
        return kept, "writing"
    if (text := _RUNS.result(task)) is None:
        return kept, "failed"
    if not any(built.missing(text)):
        return text, "ready"
    return text, "failed" if _RUNS.cooling(key) else "writing"


__all__ = ["Request", "workspace_briefing"]
