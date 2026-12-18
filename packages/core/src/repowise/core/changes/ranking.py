"""Which components changed most in a window of changes, and why.

One ranking feeds every "what changed" surface: the briefing's order
(:mod:`.briefing`) and the knowledge graph's "since" highlight. A busy week
touches most of a codebase (39-100% of modules on the repositories we
measured), so lighting every touched component says nothing; each component
is ranked against the others in the same window instead, on four signals:

* production lines changed in it (files whose ``code_origin`` is production);
* what the changes did to its shape: production files added, new links
  between components, dependencies declared or dropped (:mod:`.structure`);
* public API removed or changed in a way not known to be safe;
* changes whose summary says something a user would notice, when summaries
  exist (a headline not marked ``Docs:``, ``Tests:`` or ``Internal:``).

Each signal is turned into a rank among the window's components, so a model's
own sense of significance never sets the order, and one huge change cannot
drown the rest. :func:`rank_components` is pure; :func:`window_facts` gathers
what it reads.

Structure facts cost a git read per change and a parse of both sides for the
API comparison, so they are read for the window's largest changes only
(:data:`STRUCTURE_CHANGES`, by production lines, plus every change that edits
a dependency manifest), once each: :func:`fill_shapes` keeps them in
``change_shapes``, and a change's kept checklist supplies them when it has
one. :func:`window_facts` only reads what is kept; :class:`Coverage` says how
many were read and how many are still to read.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

#: The largest changes (by production lines) whose structure a window reads.
STRUCTURE_CHANGES = 30

#: Structure reads at once, each on its own session.
CONCURRENCY = 4

#: Components lit on the map and led with in a briefing, at most.
HIGHLIGHT_MAX = 7

#: Weight of each signal's rank in a component's score; they sum to 1.
WEIGHTS = {"lines": 0.45, "structure": 0.2, "breaking": 0.2, "visible": 0.15}

#: Headline prefixes a summary uses for a change nobody using the product sees.
QUIET_PREFIXES = ("Docs:", "Tests:", "Internal:")


@dataclass(frozen=True, slots=True)
class Shape:
    """What one change did to the code's shape; a fact is ``None`` when unread."""

    files: list[dict[str, Any]] = field(default_factory=list)
    dependencies: list[dict[str, Any]] | None = None
    links: list[dict[str, Any]] | None = None
    api: list[dict[str, Any]] | None = None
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


#: ``(fact, signal, the row's path key)`` for the facts that land in one component.
_PLACED_FACTS = (("dependencies", "dependencies", "manifest"), ("api", "breaking", "path"))


def _component_rows(shape: Shape, component_of: Mapping[str, str]) -> Iterable[tuple[str, str]]:
    """``(component, signal)`` for each structure fact of *shape*; a link counts
    for both of its ends."""
    added = (r["path"] for r in shape.files if r["status"] == "added")
    yield from ((c, "files_added") for p in added if (c := component_of.get(p)))
    for row in shape.links or ():
        yield row["from_component"], "links"
        yield row["to_component"], "links"
    for fact, signal, key in _PLACED_FACTS:
        for row in getattr(shape, fact) or ():
            if c := component_of.get(row.get(key) or ""):
                yield c, signal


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
        for comp, kind in _component_rows(ch.shape or Shape(), component_of):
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
        if origins.get(path) == "production" and (comp := component_of.get(path)):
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
    return Shape(list(facts.files), facts.dependencies, facts.links, facts.api)


def kept_shape(row: Any) -> Shape | None:
    """The structure kept on the change's checklist, or ``None`` when none is kept."""
    from repowise.core.changes.collect import cached_evidence

    evidence = cached_evidence(row)
    item = evidence.item("structure") if evidence is not None else None
    if item is None or not isinstance(item.value, Mapping):
        return None
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in item.details:
        rows[d.get("kind", "")].append(d)
    value = item.value
    return Shape(
        rows["file"],
        None if value.get("dependencies") is None else rows["dependency"],
        None if value.get("links") is None else rows["link"],
        None if value.get("api") is None else rows["api"],
    )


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
SHAPE_VERSION = 1


def shape_dict(shape: Shape) -> dict[str, Any]:
    return {
        "files": shape.files,
        "dependencies": shape.dependencies,
        "links": shape.links,
        "api": shape.api,
        "failed": shape.failed,
    }


def shape_of(data: Mapping[str, Any]) -> Shape:
    return Shape(
        list(data.get("files") or []),
        data.get("dependencies"),
        data.get("links"),
        data.get("api"),
        bool(data.get("failed")),
    )


async def read_shapes(
    session: Any, repo_id: str, repo_root: Path | str, rows: Sequence[Any]
) -> dict[str, Shape]:
    """``{head_sha: Shape}`` for *rows*, read now side by side, each on its own session."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from repowise.core.changes.collect import change_structure

    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(row: Any) -> tuple[str, Shape]:
        async with gate, AsyncSession(session.bind, expire_on_commit=False) as reader:
            try:
                facts = await change_structure(reader, repo_id, repo_root, row)
            except Exception as exc:
                # One unreadable change costs its own facts only, and is kept
                # as read with every fact unknown, so no request reads it again.
                logger.debug("change_shape_failed", change=row.change_id, error=str(exc))
                # Ceiling: a transient failure (a git lock) is kept too, until
                # SHAPE_VERSION moves; reading it on every request would cost
                # every reader the same failing parse.
                return row.head_sha, Shape(failed=True)
        return row.head_sha, shape_from_facts(facts)

    return dict(await asyncio.gather(*(one(r) for r in rows)))


async def fill_shapes(
    session: Any, repo_id: str, repo_root: Path | str, rows: Sequence[Any]
) -> int:
    """Read and keep the shape of each of *rows*; returns how many were kept.

    Nothing is kept while an index runs (the store is its own until it
    finishes): the shapes are read again on the next request.
    """
    from repowise.core.persistence.crud import keep_change_shapes
    from repowise.core.pipeline.commit_health_drain import _run_active

    shapes = await read_shapes(session, repo_id, repo_root, rows)
    if not shapes or _run_active(Path(repo_root)):
        return 0
    try:
        await keep_change_shapes(
            session, repo_id, {sha: shape_dict(s) for sha, s in shapes.items()}, SHAPE_VERSION
        )
        await session.commit()
    except Exception as exc:  # a busy store: the next request reads them again
        logger.debug("change_shapes_keep_failed", error=str(exc))
        await session.rollback()
        return 0
    return len(shapes)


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

    by_id: dict[str, ChangeFacts] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_id", {c.change_id: c for c in self.changes})

    def change(self, change_id: str) -> ChangeFacts:
        return self.by_id[change_id]


async def _components(
    session: Any, repo_id: str, repo_root: Path | str, paths: list[str]
) -> tuple[dict[str, str], dict[str, dict[str, str | None]]]:
    """``(component_of, components)`` over the repository's catalog; the
    window's own paths are resolved too, as a deleted file is still in it."""
    from repowise.core.components import resolve_components
    from repowise.core.components.store import load_repo_components

    known = (await load_repo_components(session, repo_id, repo_root)).resolved.components
    mine = resolve_components(
        [c for c in known if c.declared], [c for c in known if not c.declared], paths
    )
    component_of = {p: name for name, files in mine.files.items() for p in files}
    info = {c.name: {"title": c.title, "root": c.root} for c in known}
    return component_of, info


async def window_facts(
    session: Any, repo_id: str, repo_root: Path | str, rows: Sequence[Any]
) -> WindowFacts:
    """Read what the ranking needs about *rows*, the window's stored changes."""
    from repowise.core.changes.collect import file_origins
    from repowise.core.changes.summary import summaries_for
    from repowise.core.persistence.crud import get_change_shapes

    rows = list(rows)
    files = {r.change_id: stored_files(r) for r in rows}
    paths = sorted({f["path"] for fs in files.values() for f in fs})
    origins = await file_origins(session, repo_id, paths)
    component_of, components = await _components(session, repo_id, repo_root, paths)
    summaries = await summaries_for(session, repo_id, [r.head_sha for r in rows])
    lines = {r.change_id: production_lines(files[r.change_id], origins, component_of) for r in rows}
    totals = {cid: sum(v.values()) for cid, v in lines.items()}
    stored = await get_change_shapes(session, repo_id, [r.head_sha for r in rows], SHAPE_VERSION)
    shapes = {
        r.change_id: s
        for r in rows
        if (s := kept_shape(r) or (shape_of(stored[r.head_sha]) if r.head_sha in stored else None))
    }
    pending = structure_targets(rows, totals, shapes)
    # Paths a structure fact names that the window's file lists did not (a
    # capped list, a link's other end) are resolved too.
    extra = sorted({p for s in shapes.values() for p in _shape_paths(s)} - set(component_of))
    if extra:
        more, _ = await _components(session, repo_id, repo_root, extra)
        component_of |= more
    changes = [
        ChangeFacts(
            change_id=r.change_id,
            title=r.title or "",
            merged_at=r.merged_at,
            lines=lines[r.change_id],
            headline=(summaries.get(r.head_sha) or {}).get("headline"),
            visible=is_visible(summaries.get(r.head_sha)),
            shape=shapes.get(r.change_id),
            head_sha=r.head_sha,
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
    return WindowFacts(rows, changes, component_of, components, summaries, coverage, pending)


def _shape_paths(shape: Shape) -> Iterable[str]:
    for row in shape.files:
        yield row["path"]
    for row in (shape.dependencies or []) + (shape.api or []):
        if p := row.get("manifest") or row.get("path"):
            yield p


__all__ = [
    "HIGHLIGHT_MAX",
    "STRUCTURE_CHANGES",
    "ChangeFacts",
    "Coverage",
    "RankedComponent",
    "Shape",
    "WindowFacts",
    "fill_shapes",
    "highlight_count",
    "is_visible",
    "production_lines",
    "rank_components",
    "window_facts",
]
