"""The "since you looked" briefing: what changed in a window, ranked and explained.

A window is the changes merged since a marker (a reader's last visit), or in
the 7 or 30 days before the newest change. The briefing is built from the
component ranking (:mod:`.ranking`): the top components are its themes, each
with the changes behind it, then the measured shape of the code (files,
dependencies, links between components) and what might break (public API
removed or changed). That much needs no model and is always served.

With a model configured (and ``changes.summaries`` on, online), the repo's own
model also writes the briefing as prose over the stored change summaries and
the measured facts, at one of two depths: ``plain`` for someone who directs
the product, ``technical`` for an engineer who owns the code. The prose is
written once per window of changes and depth (:func:`window_key`) and kept in
``change_briefings``; a later reader of the same window reads it back.

Reading structure facts and writing prose take seconds, so neither runs on a
request's clock unless the caller waits: :func:`briefing` starts the work as a
task in this process, answers with what is ready, and says what is still
coming (``coverage.structure_pending``, ``prose_status``). Nothing here runs
during an index or update.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from repowise.core.changes.ranking import (
    OUTSIDE,
    RankedComponent,
    WindowFacts,
    fill_shapes,
    rank_components,
    window_facts,
)
from repowise.core.git_sha import is_full_sha
from repowise.core.utc import as_utc

logger = structlog.get_logger(__name__)

#: Window names and their length in days, back from the newest change.
WINDOW_DAYS = {"7d": 7, "30d": 30}
#: A window from a reader's own marker.
SINCE = "since"
DEPTHS = ("plain", "technical")

#: Bumped when the prompt or the material changes; older briefings are written again.
PROMPT_VERSION = 1
OPERATION = "change_briefing"
MAX_TOKENS = 3_000

#: Changes listed under each theme, and in the material per theme.
THEME_CHANGES = 5
MATERIAL_CHANGES = 10
#: Changes outside the themes the material still names, by size.
MATERIAL_OTHERS = 25
#: Rows listed per measured fact.
FACT_ROWS = 20

_WORDS = {"plain": 350, "technical": 600}
_READER = {
    "plain": (
        "Reader: someone who uses or directs the product and may not program. "
        "No jargon; when a technical word is unavoidable, explain it in five words."
    ),
    "technical": (
        "Reader: an engineer who owns this codebase. Name components, files and mechanisms."
    ),
}

SYSTEM_PROMPT = """You write a 'since you last looked' briefing about a codebase that changed.
Use only the material given and cite change ids in square brackets, like [pr-12]. Plain words, no em dashes, no hype.
Lead with what matters most. The material lists components in ranked order, most changed first: follow that order, group by theme not by change, and say plainly when most changes were small.
The structural and breaking facts are measured: never contradict them, and never call anything breaking that they do not list.
Return markdown, at most {words} words, with these sections:
## The short version (3 bullets)
## What is different now (themes, each with the changes behind it)
## Shape of the code (only the measured structural facts: new parts, new dependencies, new links between components; or "No structural change.")
## Might break for you (each measured public API removal or incompatible change, with its change id; or "Nothing measured changes a public interface.")
## Keep in mind (new rules or surprises from the notes; leave the section out when there are none)
{reader}"""

MIGHT_BREAK = "## Might break for you"
NOTHING_BREAKS = "Nothing measured changes a public interface."


# -- the window -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Window:
    kind: str
    since: datetime
    until: datetime | None = None
    #: The newest change's merge time a ``7d``/``30d`` window counts back from,
    #: and the inclusive end of every window (a change merged meanwhile waits
    #: for the next read).
    anchor: datetime | None = None
    #: A ``since`` window from a reader's cursor: changes first stored after this.
    after: datetime | None = None
    #: The store as this window read it: newest ``created_at``, newest change's head.
    stored: datetime | None = None
    head: str | None = None
    #: The newest change the reader saw is no longer stored (history was
    #: rewritten), or the store was built afresh since.
    history_reset: bool = False
    #: The oldest stored change's merge time: history before it is not indexed.
    oldest: datetime | None = None

    @property
    def history_from(self) -> datetime | None:
        """When indexed history starts, if after the window's start: a 30 day
        window over 13 days of history says so rather than claim 30."""
        if self.after is not None or self.oldest is None or self.oldest <= self.since:
            return None
        return self.oldest

    @property
    def cursor(self) -> str | None:
        """What a reader keeps to ask for "since last visit" next time."""
        return format_cursor(self.stored, self.head)


#: ``<created_at ISO>~<head sha>``; opaque to readers, see :func:`parse_cursor`.
_CURSOR_SEP = "~"


def format_cursor(stored: datetime | None, head: str | None) -> str | None:
    stored = as_utc(stored)
    if stored is None or not head:
        return None
    return f"{stored.isoformat()}{_CURSOR_SEP}{head}"


def parse_cursor(cursor: str) -> tuple[datetime, str]:
    """``(stored through, head sha)`` of a cursor :func:`format_cursor` wrote;
    ``ValueError`` on anything else."""
    stamp, sep, head = cursor.partition(_CURSOR_SEP)
    if not sep or not is_full_sha(head):
        raise ValueError(f"not a briefing cursor: {cursor!r}")
    moment = as_utc(datetime.fromisoformat(stamp))
    if moment is None:
        raise ValueError(f"not a briefing cursor: {cursor!r}")
    return moment, head


async def resolve_window(
    session: Any,
    repo_id: str,
    kind: str,
    since: datetime | None = None,
    after: str | None = None,
) -> Window | None:
    """The window *kind* names; ``None`` when the repository has no changes.

    ``7d`` and ``30d`` count back from the newest merged change, so an idle
    repository still shows its last stretch of work; ``since`` starts at *since*.
    With *after* (a cursor from an earlier briefing) a ``since`` window holds
    the changes first stored after it instead, whatever their merge time: a
    change merged in the same second as one the reader saw, indexed later,
    backdated, or brought in by a release branch merged since. *since* is then
    only the date the reader is told.
    """
    from repowise.core.persistence.crud import change_first_stored, get_store_mark

    mark = await get_store_mark(session, repo_id)
    newest = as_utc(mark.newest)
    if newest is None:
        return None
    common = {
        "anchor": newest,
        "stored": as_utc(mark.stored),
        "head": mark.head,
        "oldest": as_utc(mark.oldest),
    }
    start = as_utc(since)
    if kind == SINCE:
        if start is None:
            raise ValueError("a 'since' window needs a start")
        if after is None:
            # UTC throughout: SQLite drops an offset, so 10:00+05:30 would read as 10:00 UTC.
            return Window(SINCE, start, **common)
        seen, seen_head = parse_cursor(after)
        first = as_utc(mark.first_stored)
        if first is not None and first > seen:
            # Every change was stored after the cursor: the store was built
            # afresh (a new database, ``init --force``), so by the cursor all
            # of history is new. Count by merge time from the reader's date.
            return Window(SINCE, start, history_reset=True, **common)
        # The newest change the reader saw is gone: history was rewritten,
        # and the changes stored since are the rewritten ones.
        gone = await change_first_stored(session, repo_id, seen_head) is None
        return Window(SINCE, start, after=seen, history_reset=gone, **common)
    if kind not in WINDOW_DAYS:
        raise ValueError(f"unknown window {kind!r}; one of {', '.join([*WINDOW_DAYS, SINCE])}")
    return Window(kind, newest - timedelta(days=WINDOW_DAYS[kind]), **common)


async def window_rows(session: Any, repo_id: str, window: Window) -> list[Any]:
    """The window's stored changes, newest merged first, as the store stood
    when the window was resolved."""
    from repowise.core.persistence.crud import ChangeFilter, list_changes

    if window.after is not None:
        where = ChangeFilter(stored_after=window.after, stored_through=window.stored)
    else:
        where = ChangeFilter(
            since=window.since,
            until=window.until,
            through=window.anchor,
            stored_through=window.stored,
        )
    rows, _ = await list_changes(session, repo_id, where, limit=None)
    return rows


def window_key(facts: WindowFacts, depth: str) -> str:
    """What a kept briefing is keyed by: the very material the model reads at
    *depth*, under this prompt. A window whose changes, summaries, structure or
    components moved is a new briefing; two markers over the same changes share one."""
    ranked = rank_components(facts.changes, facts.component_of)
    raw = f"{PROMPT_VERSION}\n{depth}\n{material(facts, ranked, depth)}"
    return hashlib.sha256(raw.encode()).hexdigest()


# -- the deterministic briefing -------------------------------------------------------


def _iso(moment: datetime | None) -> str | None:
    moment = as_utc(moment)
    return moment.isoformat() if moment else None


def _change_entry(facts: WindowFacts, change_id: str, lines: int | None = None) -> dict[str, Any]:
    ch = facts.change(change_id)
    entry: dict[str, Any] = {
        "id": ch.change_id,
        "title": ch.title,
        "headline": ch.headline,
        "merged_at": _iso(ch.merged_at),
    }
    if lines is not None:
        entry["production_lines"] = lines
    return entry


def _theme(facts: WindowFacts, rc: RankedComponent) -> dict[str, Any]:
    info = facts.components.get(rc.name) or {}
    by_change = {c.change_id: c.lines.get(rc.name, 0) for c in facts.changes}
    return {
        "component": rc.name,
        "title": info.get("title"),
        "root": info.get("root"),
        "score": rc.score,
        "highlight": rc.highlight,
        "signals": rc.signals,
        "changes": [
            _change_entry(facts, cid, by_change[cid]) for cid in rc.changes[:THEME_CHANGES]
        ],
        "more_changes": max(len(rc.changes) - THEME_CHANGES, 0),
    }


def _fact_rows(facts: WindowFacts, fact: str) -> list[dict[str, Any]]:
    """Every row of one structure fact across the window, each with its change id
    and the component it lands in."""
    out = []
    for ch in facts.changes:
        for row in getattr(ch.shape, fact, None) or []:
            where = row.get("path") or row.get("manifest") or ""
            out.append(
                {
                    "change_id": ch.change_id,
                    "component": facts.component_of.get(where, OUTSIDE),
                    **row,
                }
            )
    return out


def _shape(facts: WindowFacts) -> dict[str, Any]:
    files = _fact_rows(facts, "files")
    links = _fact_rows(facts, "links")
    return {
        "files": {s: sum(r["status"] == s for r in files) for s in ("added", "removed", "renamed")},
        "files_added": [r for r in files if r["status"] == "added"][:FACT_ROWS],
        "dependencies": _fact_rows(facts, "dependencies")[:FACT_ROWS],
        "links": links[:FACT_ROWS],
        "links_total": len(links),
    }


def build_briefing(
    window: Window, facts: WindowFacts, ranked: Sequence[RankedComponent], depth: str
) -> dict[str, Any]:
    """The briefing every surface serves, before any prose."""
    themes = [rc for rc in ranked if rc.highlight]
    in_themes = {cid for rc in themes for cid in rc.changes}
    breaking = _fact_rows(facts, "api")
    production = sum(1 for c in facts.changes if any(v > 0 for v in c.lines.values()))
    # Inclusive: the newest change the window holds (rows are newest first).
    newest = facts.rows[0].merged_at if facts.rows else None
    return {
        "window": {
            "kind": window.kind,
            "since": _iso(window.since),
            "until": _iso(newest or window.until or window.anchor),
            "cursor": window.cursor,
            "history_reset": window.history_reset,
            "history_from": _iso(window.history_from),
            "changes": len(facts.rows),
            "production_changes": production,
            "components_touched": len(ranked),
        },
        "depth": depth,
        "themes": [_theme(facts, rc) for rc in themes],
        "might_break": breaking[:FACT_ROWS],
        "might_break_total": len(breaking),
        "shape": _shape(facts),
        "other_changes": len(facts.rows) - len(in_themes),
        "ranked": [
            {
                "component": rc.name,
                "root": (facts.components.get(rc.name) or {}).get("root"),
                "score": rc.score,
                "highlight": rc.highlight,
            }
            for rc in ranked
        ],
        # Every component's directory, touched or not, so a map lighting one
        # can leave a quiet component nested inside it faint.
        "roots": {n: c["root"] for n, c in facts.components.items() if c.get("root")},
        "coverage": {
            "changes": facts.coverage.changes,
            "structure_read": facts.coverage.structure_read,
            "structure_pending": facts.coverage.structure_pending,
            "structure_failed": facts.coverage.structure_failed,
            "summaries": facts.coverage.summaries,
        },
        "prose": None,
        "prose_status": "none",
    }


# -- the prose ----------------------------------------------------------------------


def _material_line(facts: WindowFacts, change_id: str, depth: str) -> str:
    ch = facts.change(change_id)
    summary = facts.summaries.get(ch.head_sha) or {}
    parts = [f"[{change_id}] {summary.get('headline') or ch.title}"]
    keys = ("before_after", "architecture", "watch")
    if depth == "technical":
        keys = ("mechanism", "architecture", "watch")
    parts += [f"{k}: {v}" for k in keys if (v := summary.get(k)) and v != "none"]
    return "- " + " | ".join(parts)


def signals_text(signals: Mapping[str, int]) -> str:
    """A component's counts in words, largest signal first, the empty ones left out."""
    names = (
        ("lines", "production lines"),
        ("changes", "changes"),
        ("files_added", "files added"),
        ("links", "new links"),
        ("dependencies", "dependency changes"),
        ("breaking", "public API changes"),
    )
    return ", ".join(f"{signals[k]:,} {label}" for k, label in names if signals.get(k))


def _fact_text(row: Mapping[str, Any]) -> str:
    kind = row.get("kind")
    if kind == "dependency":
        return (
            f"dependency {row['change']}: {row['name']} ({row['ecosystem']}) in {row['manifest']}"
        )
    if kind == "link":
        return f"new link {row['from_component']} -> {row['to_component']} ({row['from']} imports {row['to']})"
    if kind == "api":
        what = "removed" if row.get("change") == "removed" else "changed incompatibly"
        why = f": {row['reason']}" if row.get("reason") else ""
        return f"public {row.get('symbol')} in {row.get('path')} {what}{why}"
    return f"file {row.get('status')}: {row.get('path')}"


def material(facts: WindowFacts, ranked: Sequence[RankedComponent], depth: str) -> str:
    """What the model reads: ranked components with their changes, then the facts."""
    merged = sorted(_iso(c.merged_at) or "" for c in facts.changes)
    out = [
        f"Window: {len(facts.rows)} changes merged from {merged[0][:10]} to {merged[-1][:10]};"
        f" {len(ranked)} components changed."
    ]
    listed: set[str] = set()
    for i, rc in enumerate([r for r in ranked if r.highlight], 1):
        out.append(f"\n### {rc.name} (rank {i}: {signals_text(rc.signals)})")
        out += [_material_line(facts, cid, depth) for cid in rc.changes[:MATERIAL_CHANGES]]
        listed.update(rc.changes[:MATERIAL_CHANGES])
    others = [c for c in facts.changes if c.change_id not in listed][:MATERIAL_OTHERS]
    if others:
        out.append("\n### Other changes")
        out += [_material_line(facts, c.change_id, depth) for c in others]
    out += _facts_section(facts, "Structural facts (measured)", ("files", "dependencies", "links"))
    out += _facts_section(facts, "Breaking facts (measured)", ("api",))
    return "\n".join(out)


def _facts_section(facts: WindowFacts, title: str, kinds: Sequence[str]) -> list[str]:
    """One measured-facts section of the material; files only where added."""
    rows = [
        r for k in kinds for r in _fact_rows(facts, k) if k != "files" or r.get("status") == "added"
    ]
    lines = [f"- [{r['change_id']}] {_fact_text(r)}" for r in rows[:FACT_ROWS]]
    return [f"\n### {title}", *(lines or ["- none"])]


_CITATION = re.compile(r"\[([A-Za-z]+-[0-9A-Za-z._-]+)\]")


def clean_prose(text: str, known: set[str], breaking: Sequence[Mapping[str, Any]] = ()) -> str:
    """The model's briefing held to the rules: no em dashes, no citation of a
    change outside the window, and a "Might break for you" section always,
    written from the measured *breaking* rows when the model left it out."""
    text = text.strip().replace(" — ", ", ").replace("—", ", ")
    text = _CITATION.sub(lambda m: m.group(0) if m.group(1) in known else "", text)
    if MIGHT_BREAK.lower() not in text.lower():
        rows = [f"- {_fact_text(r)} [{r['change_id']}]" for r in breaking[:FACT_ROWS]]
        text += f"\n\n{MIGHT_BREAK}\n\n" + ("\n".join(rows) or NOTHING_BREAKS)
    return text


async def write_prose(provider: Any, text: str, depth: str) -> str | None:
    """The model's briefing over *text*, or ``None`` when the call failed."""
    from repowise.core.providers.llm.base import light_reasoning

    system = SYSTEM_PROMPT.format(words=_WORDS[depth], reader=_READER[depth])
    try:
        reply = await provider.generate(
            system,
            text,
            max_tokens=MAX_TOKENS,
            temperature=0.2,
            reasoning=light_reasoning(provider),
        )
    except Exception as exc:
        logger.debug("change_briefing_failed", error=f"{type(exc).__name__}: {exc}")
        return None
    return reply.content or None


# -- one request ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Request:
    """What a surface asks for."""

    window: str = "7d"
    since: datetime | None = None
    depth: str = "plain"
    #: A ``since`` window's cursor (``window.cursor`` of an earlier briefing).
    after: str | None = None

    def __post_init__(self) -> None:
        if self.depth not in DEPTHS:
            raise ValueError(f"unknown depth {self.depth!r}; one of {', '.join(DEPTHS)}")
        if self.after is not None:
            if self.window != SINCE:
                raise ValueError("a cursor needs a 'since' window")
            parse_cursor(self.after)


#: What a briefing task ends with: ``(window key, prose)``, or ``None``.
_Done = tuple[str, str] | None

#: Work under way in this process, one per repository, window and depth, so
#: readers asking for the same briefing share one.
_TASKS: dict[tuple[str, str, str, str], asyncio.Task[_Done]] = {}


def prose_wanted(repo_root: Path | str) -> bool:
    """The same gate as change summaries: switch on, online, a model configured."""
    from repowise.core.changes.summary import summaries_wanted

    return summaries_wanted(repo_root)


async def _read(
    factory: Any, repo_id: str, root: Path, req: Request
) -> tuple[Window | None, WindowFacts | None, str | None, str | None]:
    """``(window, facts, key, kept prose)`` as stored now."""
    from repowise.core.persistence.crud import get_change_briefing
    from repowise.core.persistence.database import get_session

    async with get_session(factory) as session:
        window = await resolve_window(session, repo_id, req.window, req.since, req.after)
        if window is None:
            return None, None, None, None
        rows = await window_rows(session, repo_id, window)
        facts = await window_facts(session, repo_id, root, rows)
        if not rows:
            return window, facts, None, None
        key = window_key(facts, req.depth)
        kept = await get_change_briefing(session, repo_id, key, req.depth, PROMPT_VERSION)
    return window, facts, key, kept


async def _complete(factory: Any, repo_id: str, root: Path, req: Request) -> tuple[str, str] | None:
    """Read the structure still missing, then write and keep the prose when a
    model is configured; returns ``(key, prose)``, the key naming the window
    of changes the prose is about (``None`` without prose)."""
    from repowise.core.persistence.database import get_session

    _, facts, key, kept = await _read(factory, repo_id, root, req)
    if facts is not None and facts.pending:
        async with get_session(factory) as session:
            await fill_shapes(session, repo_id, root, facts.pending)
        _, facts, key, kept = await _read(factory, repo_id, root, req)
    if key is None or facts is None:
        return None
    if kept:
        return key, kept
    if not _may_write(facts, root, key):
        return None
    prose = await _write_and_keep(factory, repo_id, root, req, facts, key)
    if prose is None:
        _FAILED[key] = time.monotonic()
    return (key, prose) if prose else None


def _may_write(facts: WindowFacts, root: Path, key: str) -> bool:
    """Whether to call the model now. Prose written before the structure is
    read would say nothing breaks, and be kept; nothing is spent or written
    beside a running index; a failed call waits out :data:`RETRY_SECONDS`."""
    if facts.pending or not prose_wanted(root) or _index_running(root):
        return False
    return time.monotonic() - _FAILED.get(key, -RETRY_SECONDS) >= RETRY_SECONDS


async def _write_and_keep(
    factory: Any, repo_id: str, root: Path, req: Request, facts: WindowFacts, key: str
) -> str | None:
    from repowise.core.changes.summary import build_provider
    from repowise.core.generation.cost_tracker import CostTracker
    from repowise.core.persistence.crud import keep_change_briefing
    from repowise.core.persistence.database import get_session
    from repowise.core.pipeline.commit_health_drain import _run_active

    provider = build_provider(root, CostTracker(session_factory=factory, repo_id=repo_id))
    if provider is None:
        return None
    ranked = rank_components(facts.changes, facts.component_of)
    with provider._cost_tracker.record_as(OPERATION):
        raw = await write_prose(provider, material(facts, ranked, req.depth), req.depth)
    if not raw:
        return None
    text = clean_prose(raw, {r.change_id for r in facts.rows}, _fact_rows(facts, "api"))
    if _run_active(root):  # the store is the index's until it finishes; serve, do not keep
        return text
    with contextlib.suppress(Exception):  # a busy store: the next reader writes it again
        async with get_session(factory) as session:
            await keep_change_briefing(
                session,
                repo_id,
                key,
                req.depth,
                PROMPT_VERSION,
                text,
                provider=str(getattr(provider, "provider_name", "") or ""),
                model=str(getattr(provider, "model_name", "") or ""),
            )
    return text


#: When the model call for a briefing key last failed; it is not tried again for
#: :data:`RETRY_SECONDS`, so a reader polling a failing briefing does not pay per poll.
_FAILED: dict[str, float] = {}
RETRY_SECONDS = 600.0


def _key(repo_id: str, req: Request) -> tuple[str, str, str, str]:
    return (repo_id, req.window, f"{_iso(req.since) or ''}|{req.after or ''}", req.depth)


def _finished(key: tuple[str, str, str, str], task: asyncio.Task[_Done]) -> None:
    if _TASKS.get(key) is task:
        _TASKS.pop(key, None)
    _result(task)  # an error is logged whether or not a reader waited for it


def _task(key: tuple[str, str, str, str], start: Any) -> asyncio.Task[_Done]:
    task = _TASKS.get(key)
    if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
        task = asyncio.create_task(start())
        _TASKS[key] = task
        task.add_done_callback(lambda t, k=key: _finished(k, t))
    return task


async def _waited(task: asyncio.Task[_Done], wait: float | None) -> bool:
    """Whether *task* finished within *wait* seconds (``None``: however long it takes)."""
    if wait is None or wait > 0:
        await asyncio.wait({task}, timeout=wait)
    return task.done()


def _result(task: asyncio.Task[_Done]) -> _Done:
    """A finished task's ``(key, prose)``; a failed one is logged and has none."""
    if task.cancelled():
        return None
    if exc := task.exception():
        logger.warning("change_briefing_task_failed", error=f"{type(exc).__name__}: {exc}")
        return None
    return task.result()


def _status(
    task: asyncio.Task[_Done] | None,
    wanted: bool,
    prose: str | None,
    facts: WindowFacts,
    root: Path,
) -> str:
    if not facts.rows:
        return "none"
    if prose:
        return "ready"
    if not wanted:
        return "off"
    # Still running, or waiting out a running index (and the structure it kept from being kept).
    if (task is not None and not task.done()) or facts.pending or _index_running(root):
        return "writing"
    return "failed"


async def briefing(
    factory: Any,
    repo_id: str,
    repo_root: Path | str,
    req: Request,
    *,
    wait: float | None = 0.0,
) -> dict[str, Any] | None:
    """The briefing for *req*; ``None`` when the repository has no changes.

    Structure still to read and prose still to write are started as one task
    in this process; the answer waits for it up to *wait* seconds (``None``:
    until done) and otherwise carries what is ready, with
    ``coverage.structure_pending`` and ``prose_status: "writing"``.
    """
    root = Path(repo_root)
    window, facts, key, kept = await _read(factory, repo_id, root, req)
    if facts is None:
        return None
    wanted = bool(facts.rows) and prose_wanted(root)
    task = _start(factory, repo_id, root, req, facts, wanted and not kept)
    if task is not None and await _waited(task, wait):
        window, facts, key, kept = await _read(factory, repo_id, root, req)
        kept = kept or _prose_for(task, key)
    if window is None or facts is None:  # the changes were dropped meanwhile
        return None
    out = build_briefing(
        window, facts, rank_components(facts.changes, facts.component_of), req.depth
    )
    out["prose"] = kept
    out["prose_status"] = _status(task, wanted, kept, facts, root)
    if _index_running(root):
        # An index rewrites the store as it goes: no cursor is handed out
        # mid-run, so a reader's place never moves past what it has not written.
        out["window"]["cursor"] = None
    return out


def _prose_for(task: asyncio.Task[_Done], key: str | None) -> str | None:
    """The finished task's prose when it is about the window read now; prose
    about another set of changes (one landed meanwhile) is not this window's."""
    done = _result(task)
    return done[1] if done and done[0] == key else None


def _index_running(root: Path) -> bool:
    from repowise.core.pipeline.commit_health_drain import _run_active

    return _run_active(root)


def _start(
    factory: Any, repo_id: str, root: Path, req: Request, facts: WindowFacts, prose: bool
) -> asyncio.Task[_Done] | None:
    """The task reading what is still to read and writing the prose; ``None``
    when nothing is left to do."""
    if not facts.rows or not (facts.pending or prose):
        return None
    return _task(_key(repo_id, req), lambda: _complete(factory, repo_id, root, req))


__all__ = [
    "DEPTHS",
    "PROMPT_VERSION",
    "SINCE",
    "WINDOW_DAYS",
    "Request",
    "Window",
    "briefing",
    "build_briefing",
    "clean_prose",
    "format_cursor",
    "material",
    "parse_cursor",
    "resolve_window",
    "window_key",
]
