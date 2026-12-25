"""Which components changed most in a window of changes, and why.

One ranking feeds every "what changed" surface: the briefing's order
(:mod:`.briefing`) and the knowledge graph's "since" highlight. A busy week
touches most of a codebase (39-100% of modules on the repositories we
measured), so lighting every touched component says nothing; each component
is ranked against the others in the same window instead, on four signals:

* production lines changed in it (files whose ``code_origin`` is production);
* what the changes did to its shape: production files added, new links
  between components, dependencies declared or dropped (:mod:`.structure`);
* public API measured removed or changed in a breaking way between the window's
  two ends (a row of :mod:`.interface` whose ``certainty`` is ``measured``; an
  unconfirmed one never lifts a component);
* changes whose summary says something a user would notice, when summaries
  exist (a headline not marked ``Docs:``, ``Tests:`` or ``Internal:``).

Each signal is turned into a rank among the window's components, so a model's
own sense of significance never sets the order, and one huge change cannot
drown the rest. :func:`rank_components` is pure; :func:`window_facts` gathers
what it reads.

Structure facts cost a git read per change, so they are read for the window's
largest changes only
(:data:`STRUCTURE_CHANGES`, by production lines, plus every change that edits
a dependency manifest), once each: :func:`fill_shapes` keeps them in
``change_shapes``. :func:`window_facts` only reads what is kept, and
:class:`Coverage` says how many were read and how many are still to read.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import structlog

from repowise.core.changes import interface as iface
from repowise.core.changes.structure import MEASURED, certainty_of

logger = structlog.get_logger(__name__)

#: The largest changes (by production lines) whose structure a window reads.
STRUCTURE_CHANGES = 30

#: Structure reads at once, each on its own session.
CONCURRENCY = 4

#: Components lit on the map and led with in a briefing, at most.
HIGHLIGHT_MAX = 7

#: Weight of each signal's rank in a component's score; they sum to 1.
WEIGHTS = {"lines": 0.5, "structure": 0.15, "breaking": 0.2, "visible": 0.15}

#: Where production code no component covers is counted (a Go repository's
#: root package, say), so the busiest code never drops out of the ranking.
OUTSIDE = "(outside components)"

#: Headline prefixes a summary uses for a change nobody using the product sees.
QUIET_PREFIXES = ("Docs:", "Tests:", "Internal:")


@dataclass(frozen=True, slots=True)
class Shape:
    """What one change did to the code's shape; a fact is ``None`` when unread."""

    files: list[dict[str, Any]] = field(default_factory=list)
    dependencies: list[dict[str, Any]] | None = None
    links: list[dict[str, Any]] | None = None
    #: The read failed: every fact is unknown, and it is not read again.
    failed: bool = False


@dataclass(frozen=True, slots=True)
class ChangeFacts:
    """One change as the ranking reads it."""

    change_id: str
    title: str
    merged_at: datetime | None
    #: Production lines added plus deleted, by component.
    lines: dict[str, int]
    headline: str | None = None
    #: ``None`` without a summary; otherwise whether a user would notice it.
    visible: bool | None = None
    shape: Shape | None = None
    head_sha: str = ""
    #: The rows of the window's interface compare this change is behind.
    breaks: Sequence[Mapping[str, Any]] = ()
    category: str = "other"
    #: Production lines added plus deleted, by file.
    files: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RankedComponent:
    name: str
    score: float
    highlight: bool
    #: ``lines``, ``changes``, ``files_added``, ``links``, ``dependencies``,
    #: ``breaking``, ``visible``: the counts behind the score.
    signals: dict[str, int]
    #: Change ids, most production lines in this component first.
    changes: list[str]


@dataclass(frozen=True, slots=True)
class Coverage:
    """How much of the window the ranking could read."""

    changes: int
    structure_read: int
    summaries: int
    #: Changes whose structure the ranking wants and has not read yet.
    structure_pending: int = 0
    #: Changes whose structure could not be read: their facts are unknown.
    structure_failed: int = 0


# -- ranking ---------------------------------------------------------------------


def _component_rows(
    change: ChangeFacts, component_of: Mapping[str, str]
) -> Iterable[tuple[str, str]]:
    """``(component, signal)`` for each structure fact of *change*; a link counts
    for both of its ends."""
    shape = change.shape or Shape()
    added = (r["path"] for r in shape.files if r["status"] == "added")
    yield from ((component_of.get(p, OUTSIDE), "files_added") for p in added)
    for row in shape.links or ():
        # Each end as the catalog names it now; the kept name when it no longer resolves.
        yield component_of.get(row["from"], row["from_component"]), "links"
        yield component_of.get(row["to"], row["to_component"]), "links"
    for row in shape.dependencies or ():
        yield component_of.get(row.get("manifest") or "", OUTSIDE), "dependencies"
    for row in change.breaks:
        # A break nothing confirmed (a move, an unknown effect) never lifts
        # a component: only a measured one counts.
        if certainty_of(row) == MEASURED:
            yield component_of.get(row.get("path") or "", OUTSIDE), "breaking"


def _signals(
    changes: Sequence[ChangeFacts], component_of: Mapping[str, str]
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """``(signals, lines)``: counts per component, and lines per component per change."""
    signals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    lines: dict[str, dict[str, int]] = defaultdict(dict)
    for ch in changes:
        for comp, n in ch.lines.items():
            if n <= 0:
                continue
            signals[comp]["lines"] += n
            signals[comp]["changes"] += 1
            signals[comp]["visible"] += bool(ch.visible)
            lines[comp][ch.change_id] = n
        for comp, kind in _component_rows(ch, component_of):
            signals[comp][kind] += 1
            lines[comp].setdefault(ch.change_id, 0)
    return signals, lines


def _rank_share(values: Mapping[str, int]) -> dict[str, float]:
    """Each key's place among the others, 1.0 for the largest value down to
    just above 0; ties share the better place, and 0 stays 0."""
    present = sorted({v for v in values.values() if v > 0}, reverse=True)
    if not present:
        return dict.fromkeys(values, 0.0)
    n = len(values)
    place = {v: sum(1 for x in values.values() if x > v) for v in present}
    return {k: (1.0 - place[v] / n) if v > 0 else 0.0 for k, v in values.items()}


def highlight_count(ranked: int) -> int:
    """How many of *ranked* components to light: never more than half of
    them, so a window never lights all it touched, and at most :data:`HIGHLIGHT_MAX`."""
    return min(HIGHLIGHT_MAX, max(1, ranked // 2)) if ranked else 0


def rank_components(
    changes: Sequence[ChangeFacts], component_of: Mapping[str, str]
) -> list[RankedComponent]:
    """The window's components, highest score first.

    *component_of* maps a path to its component, for the structure facts.
    A component counts when production code in it changed or a structure fact
    lands in it; tests, docs and other non-production edits never do.
    """
    signals, lines = _signals(changes, component_of)
    if not signals:
        return []
    struct = {
        c: s.get("files_added", 0) + s.get("links", 0) + s.get("dependencies", 0)
        for c, s in signals.items()
    }
    shares = {
        "lines": _rank_share({c: s.get("lines", 0) for c, s in signals.items()}),
        "structure": _rank_share(struct),
        "breaking": _rank_share({c: s.get("breaking", 0) for c, s in signals.items()}),
        "visible": _rank_share({c: s.get("visible", 0) for c, s in signals.items()}),
    }
    scores = {c: sum(WEIGHTS[k] * shares[k][c] for k in WEIGHTS) for c in signals}
    order = sorted(signals, key=lambda c: (-scores[c], -signals[c].get("lines", 0), c))
    lit = highlight_count(len(order))
    return [
        RankedComponent(
            name=c,
            score=round(scores[c], 4),
            highlight=i < lit,
            signals=dict(signals[c]),
            changes=sorted(lines[c], key=lambda cid, c=c: -lines[c][cid]),
        )
        for i, c in enumerate(order)
    ]


# -- gathering -------------------------------------------------------------------


def stored_files(row: Any) -> list[dict[str, Any]]:
    try:
        files = json.loads(row.files_json or "[]")
    except (TypeError, ValueError):
        return []
    return [f for f in files if isinstance(f, dict) and f.get("path")]


def production_lines(
    files: Sequence[Mapping[str, Any]], origins: Mapping[str, str], component_of: Mapping[str, str]
) -> dict[str, int]:
    """Production lines added plus deleted, by component."""
    out: dict[str, int] = defaultdict(int)
    for f in files:
        path = f["path"]
        if origins.get(path) == "production":
            comp = component_of.get(path, OUTSIDE)
            out[comp] += int(f.get("added") or 0) + int(f.get("deleted") or 0)
    return dict(out)


def is_visible(summary: Mapping[str, Any] | None) -> bool | None:
    """Whether a summary says a user would notice the change; ``None`` without one."""
    headline = (summary or {}).get("headline")
    if not headline:
        return None
    return not headline.startswith(QUIET_PREFIXES)


def shape_from_facts(facts: Any) -> Shape:
    """A :class:`~.structure.StructureFacts` as the ranking reads it."""
    return Shape(list(facts.files), facts.dependencies, facts.links)


def structure_targets(
    rows: Sequence[Any], lines: Mapping[str, int], known: Mapping[str, Shape]
) -> list[Any]:
    """The rows whose structure is still to read: the largest by production
    lines, then every one that edits a dependency manifest; never one whose
    shape is already known."""
    from repowise.core.ingestion.external_systems import is_manifest_path

    largest = sorted(
        (r for r in rows if lines.get(r.change_id, 0) > 0), key=lambda r: -lines[r.change_id]
    )[:STRUCTURE_CHANGES]
    chosen = {r.change_id for r in largest}
    manifests = [
        r
        for r in rows
        if r.change_id not in chosen and any(is_manifest_path(f["path"]) for f in stored_files(r))
    ]
    return [r for r in largest + manifests if r.change_id not in known]


#: Bumped when the structure rules change; shapes kept under an older one are read again.
SHAPE_VERSION = 2


def shape_dict(shape: Shape) -> dict[str, Any]:
    return {
        "files": shape.files,
        "dependencies": shape.dependencies,
        "links": shape.links,
        "failed": shape.failed,
    }


def shape_of(data: Mapping[str, Any]) -> Shape:
    return Shape(
        list(data.get("files") or []),
        data.get("dependencies"),
        data.get("links"),
        bool(data.get("failed")),
    )


async def _read_shape(session: Any, repo_id: str, repo_root: Path | str, row: Any) -> Shape:
    """The shape of *row*, read now on a session of its own."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from repowise.core.changes.collect import change_structure

    async with AsyncSession(session.bind, expire_on_commit=False) as reader:
        try:
            facts = await change_structure(reader, repo_id, repo_root, row, api=False)
        except Exception as exc:
            # One unreadable change costs its own facts only, and is kept
            # as read with every fact unknown, so no request reads it again.
            logger.debug("change_shape_failed", change=row.change_id, error=str(exc))
            # Ceiling: a transient failure (a git lock) is kept too, until
            # SHAPE_VERSION moves; reading it on every request would cost
            # every reader the same failing parse.
            return Shape(failed=True)
    return shape_from_facts(facts)


def _left(deadline: float | None) -> float | None:
    """The seconds to *deadline* (:func:`time.monotonic`), never below 0."""
    return None if deadline is None else max(deadline - time.monotonic(), 0.0)


async def fill_shapes(
    session: Any,
    repo_id: str,
    repo_root: Path | str,
    rows: Sequence[Any],
    deadline: float | None = None,
) -> int:
    """Read the shape of each of *rows*, :data:`CONCURRENCY` at once, and keep
    each as soon as it is read, so a run that is cut loses only the ones under
    way; returns how many were kept.

    No read is waited for past *deadline* (:func:`time.monotonic`). It stops at
    the first shape that cannot be kept, as when an index runs (the store is its
    own until it finishes): the next request goes on from there.
    """
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(row: Any) -> tuple[str, Shape]:
        async with gate:
            return row.head_sha, await _read_shape(session, repo_id, repo_root, row)

    reads = [asyncio.create_task(one(r)) for r in rows]
    waiting = set(reads)
    kept = 0
    try:
        while waiting:
            done, waiting = await asyncio.wait(
                waiting, timeout=_left(deadline), return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                logger.debug("change_shapes_cut", kept=kept, wanted=len(reads))
                break
            shapes = dict(task.result() for task in done)
            if not await _keep_shapes(session, repo_id, repo_root, shapes):
                break  # the rest would wait on the same busy store
            kept += len(shapes)
    finally:
        # Ceiling: a parse already in a thread runs to its end, its result unused.
        for task in reads:
            task.cancel()
        await asyncio.gather(*reads, return_exceptions=True)
    return kept


async def _keep_shapes(
    session: Any, repo_id: str, repo_root: Path | str, shapes: Mapping[str, Shape]
) -> bool:
    from repowise.core.persistence.crud import keep_change_shapes
    from repowise.core.pipeline.commit_health_drain import _run_active

    if _run_active(Path(repo_root)):
        return False
    try:
        await keep_change_shapes(
            session, repo_id, {sha: shape_dict(s) for sha, s in shapes.items()}, SHAPE_VERSION
        )
        await session.commit()
    except Exception as exc:  # a busy store: the next request reads it again
        logger.debug("change_shapes_keep_failed", error=str(exc))
        await session.rollback()
        return False
    return True


async def fill_facts(
    session: Any,
    repo_id: str,
    repo_root: Path | str,
    facts: WindowFacts,
    deadline: float | None = None,
) -> None:
    """Read and keep what *facts* still lacks: the pending shapes, and the
    interface compare of the window's two ends. No compare is made while an
    index runs, as none is kept then (:func:`fill_shapes`).

    What *deadline* (:func:`time.monotonic`) cuts stays pending. The shapes
    come first, as each one kept is work the next run is spared. Ceiling: the
    compare is kept whole or not at all, so one that never fits is begun again.
    """
    from repowise.core.pipeline.commit_health_drain import _run_active

    await fill_shapes(session, repo_id, repo_root, facts.pending, deadline)
    if facts.interface is not None or facts.ends is None or _run_active(Path(repo_root)):
        return
    left = _left(deadline)
    if left == 0:
        return
    try:
        async with asyncio.timeout(left) as limit:
            found = await iface.compare_window(session, repo_id, repo_root, facts.ends, facts.rows)
    except Exception as exc:
        if limit.expired():
            logger.debug("window_interface_cut")
            await session.rollback()  # it may have been cut inside a query
            return
        logger.debug("window_interface_failed", error=f"{type(exc).__name__}: {exc}")
        iface.failed(repo_id, facts.ends)
        return
    if _run_active(Path(repo_root)):
        return
    try:
        await iface.keep(session, repo_id, facts.ends, found, SHAPE_VERSION)
        await session.commit()
    except Exception as exc:  # a busy store: the next request reads it again
        logger.debug("window_interface_keep_failed", error=str(exc))
        await session.rollback()


async def _interface(
    session: Any, repo_id: str, repo_root: Path | str, rows: Sequence[Any]
) -> tuple[iface.Ends | None, iface.Interface | None]:
    """The window's two ends and the compare kept for them: ``None`` when it is
    still to make, a reason when it cannot be made."""
    from repowise.core.persistence.crud import get_repository

    if not rows:
        return None, iface.Interface([])
    indexed = getattr(await get_repository(session, repo_id), "head_commit", None)
    root = str(repo_root)
    unreadable = iface.Interface(reason=iface.UNREADABLE, failed=True)
    try:
        ends = await asyncio.to_thread(iface.window_ends, root, rows, indexed)
    except Exception as exc:
        logger.debug("window_ends_failed", error=f"{type(exc).__name__}: {exc}")
        return None, unreadable
    if ends is None:
        return None, iface.Interface(reason=iface.NOT_HERE)
    if (found := await iface.kept(session, repo_id, ends, SHAPE_VERSION)) is not None:
        return ends, found
    try:
        missing = await asyncio.to_thread(iface.missing_history, root, ends, rows)
    except Exception as exc:
        logger.debug("window_history_failed", error=f"{type(exc).__name__}: {exc}")
        return ends, unreadable
    return ends, iface.Interface(reason=missing) if missing else None


@dataclass(frozen=True, slots=True)
class WindowFacts:
    """Everything the ranking and a briefing read about one window."""

    rows: list[Any]
    changes: list[ChangeFacts]
    component_of: dict[str, str]
    #: ``{name: {"title", "root"}}`` for every component of the repository.
    components: dict[str, dict[str, str | None]]
    summaries: dict[str, dict[str, Any]]
    coverage: Coverage
    #: The rows whose structure is still to read (:func:`fill_shapes`).
    pending: list[Any] = field(default_factory=list)
    #: The window's two commits, and what the public interface lost between
    #: them; ``interface`` is ``None`` while that is still to read.
    ends: iface.Ends | None = None
    interface: iface.Interface | None = None

    by_id: dict[str, ChangeFacts] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_id", {c.change_id: c for c in self.changes})

    def change(self, change_id: str) -> ChangeFacts:
        return self.by_id[change_id]

    @property
    def unread(self) -> bool:
        """Whether :func:`fill_facts` has something left to read."""
        return bool(self.pending) or (self.ends is not None and self.interface is None)


async def window_facts(
    session: Any, repo_id: str, repo_root: Path | str, rows: Sequence[Any]
) -> WindowFacts:
    """Read what the ranking needs about *rows*, the window's stored changes."""
    from repowise.core.changes.collect import file_origins
    from repowise.core.changes.structure import components_of
    from repowise.core.changes.summary import summaries_for
    from repowise.core.persistence.crud import get_change_shapes

    rows = list(rows)
    files = {r.change_id: stored_files(r) for r in rows}
    stored = await get_change_shapes(session, repo_id, [r.head_sha for r in rows], SHAPE_VERSION)
    shapes = {r.change_id: shape_of(stored[r.head_sha]) for r in rows if r.head_sha in stored}
    # Every path a file list or a structure fact names, resolved under the
    # catalog as it is now, so a renamed component never ranks.
    paths = {f["path"] for fs in files.values() for f in fs}
    paths |= {p for s in shapes.values() for p in _shape_paths(s)}
    ends, found = await _interface(session, repo_id, repo_root, rows)
    paths |= {r["path"] for r in (found.rows if found else None) or ()}
    origins = await file_origins(session, repo_id, sorted(paths))
    component_of, known = await components_of(session, repo_id, repo_root, sorted(paths))
    summaries = await summaries_for(session, repo_id, [r.head_sha for r in rows])
    lines = {r.change_id: production_lines(files[r.change_id], origins, component_of) for r in rows}
    # The window's own target set decides whose structure counts, never what
    # an earlier, wider or narrower window happened to read: opening 7d
    # between two reads of 30d leaves 30d's ranking as it was.
    targets = structure_targets(rows, {c: sum(v.values()) for c, v in lines.items()}, {})
    chosen = {r.change_id for r in targets}
    shapes = {c: s for c, s in shapes.items() if c in chosen}
    pending = [r for r in targets if r.change_id not in shapes]
    breaks: dict[str, list[Any]] = defaultdict(list)
    for row in (found.rows if found else None) or ():
        breaks[row["change_id"]].append(row)
    changes = [
        ChangeFacts(
            change_id=r.change_id,
            title=r.title or "",
            merged_at=r.merged_at,
            lines=lines[r.change_id],
            headline=(summaries.get(r.head_sha) or {}).get("headline"),
            visible=is_visible(summaries.get(r.head_sha)),
            shape=production_shape(shapes.get(r.change_id), origins),
            head_sha=r.head_sha,
            breaks=breaks.get(r.change_id, ()),
            category=getattr(r, "category", None) or "other",
            files={
                f["path"]: int(f.get("added") or 0) + int(f.get("deleted") or 0)
                for f in files[r.change_id]
                if origins.get(f["path"]) == "production"
            },
        )
        for r in rows
    ]
    failed = sum(s.failed for s in shapes.values())
    coverage = Coverage(
        len(rows),
        len(shapes) - failed,
        sum(r.head_sha in summaries for r in rows),
        len(pending),
        failed,
    )
    components = {c.name: {"title": c.title, "root": c.root} for c in known}
    return WindowFacts(
        rows, changes, component_of, components, summaries, coverage, pending, ends, found
    )


def production_shape(shape: Shape | None, origins: Mapping[str, str]) -> Shape | None:
    """*shape* with only production files: a test or doc a change added is no
    new part of the code. Links are production already."""
    if shape is None:
        return None
    files = [r for r in shape.files if origins.get(r["path"]) == "production"]
    return replace(shape, files=files)


def _shape_paths(shape: Shape) -> Iterable[str]:
    for row in shape.files:
        yield row["path"]
    for row in shape.links or []:
        yield from (row["from"], row["to"])
    for row in shape.dependencies or []:
        if p := row.get("manifest"):
            yield p


__all__ = [
    "HIGHLIGHT_MAX",
    "OUTSIDE",
    "STRUCTURE_CHANGES",
    "ChangeFacts",
    "Coverage",
    "RankedComponent",
    "Shape",
    "WindowFacts",
    "fill_facts",
    "fill_shapes",
    "highlight_count",
    "is_visible",
    "production_lines",
    "rank_components",
    "window_facts",
]
