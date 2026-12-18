"""Grouping units into work packages: key, split by directory cluster, fold small ones.

Deterministic: the same units, weights and co-change pairs always give the
same groups and the same package ids.
"""

from __future__ import annotations

import hashlib
import posixpath
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from repowise.core.report.remediation.backlog_links import target
from repowise.core.report.remediation.model import Unit, package_id

#: The component slug of a repo's "small fixes" package of one theme.
SMALL_FIXES = "small-fixes"

Weight = Callable[[Unit], float]


@dataclass(slots=True)
class Group:
    """The units of one work package, before its fields are written."""

    id: str
    repo: str
    component: str | None
    theme: str
    units: list[Unit]
    weight: float
    #: Part number when a package over the max was split, else ``None``.
    part: int | None = None
    #: True for a repo's "small fixes" package of one theme.
    small: bool = False


def _total(units: Iterable[Unit], weight: Weight) -> float:
    return sum(weight(u) for u in units)


def _place(unit: Unit) -> str:
    """The file a unit sits in, or its component for a unit with no location (knowledge)."""
    return target(unit)[0] or unit.get("component") or ""


def _atoms(units: list[Unit], pairs: Iterable[tuple[str, str]]) -> list[list[Unit]]:
    """Units joined by co-change: files that change together stay in one atom."""
    by_file: dict[str, list[Unit]] = defaultdict(list)
    for unit in units:
        by_file[_place(unit)].append(unit)
    parent = {f: f for f in by_file}

    def find(f: str) -> str:
        while parent[f] != f:
            parent[f] = parent[parent[f]]
            f = parent[f]
        return f

    for a, b in pairs:
        if a in parent and b in parent:
            ra, rb = sorted((find(a), find(b)))
            parent[rb] = ra
    atoms: dict[str, list[Unit]] = defaultdict(list)
    for f in sorted(by_file):
        atoms[find(f)].extend(by_file[f])
    return [atoms[root] for root in sorted(atoms)]


def _chunks(atoms: list[list[Unit]], weight: Weight, cap: float) -> list[tuple[list[Unit], float]]:
    """Atoms grouped by directory. A directory over *cap* is left as its atoms."""
    clusters: dict[str, list[list[Unit]]] = defaultdict(list)
    for atom in atoms:
        clusters[posixpath.dirname(_place(atom[0]))].append(atom)
    out: list[tuple[list[Unit], float]] = []
    for directory in sorted(clusters):
        members = clusters[directory]
        flat = [u for atom in members for u in atom]
        size = _total(flat, weight)
        if size <= cap:
            out.append((flat, size))
        else:
            out.extend((atom, _total(atom, weight)) for atom in members)
    return out


def _pack(chunks: list[tuple[list[Unit], float]], cap: float) -> list[list[Unit]]:
    """Consecutive chunks into parts of at most *cap*. A chunk over *cap* stands alone."""
    parts: list[list[Unit]] = []
    current: list[Unit] = []
    size = 0.0
    for units, w in chunks:
        if current and size + w > cap:
            parts.append(current)
            current, size = [], 0.0
        current.extend(units)
        size += w
    if current:
        parts.append(current)
    return parts


def _split(
    key: tuple[str, str | None, str],
    units: list[Unit],
    weight: Weight,
    cap: float,
    pairs: Iterable[tuple[str, str]],
    *,
    small: bool = False,
) -> list[Group]:
    repo, component, theme = key
    slug = SMALL_FIXES if small else component

    def make(members: list[Unit], n: int | None = None) -> Group:
        members = sorted(members, key=lambda u: u["id"])
        return Group(
            package_id(repo, slug, theme, n),
            repo,
            component,
            theme,
            members,
            _total(members, weight),
            part=n,
            small=small,
        )

    if _total(units, weight) <= cap:
        return [make(units)]
    parts = _pack(_chunks(_atoms(units, pairs), weight, cap), cap)
    if len(parts) == 1:
        return [make(units)]
    return [make(part, n) for n, part in enumerate(parts, start=1)]


def _fold(
    groups: list[Group], weight: Weight, cap: float, floor: float, co_change: Mapping[str, Any]
) -> list[Group]:
    """Unsplit groups under *floor* join the repo's "small fixes" package of their theme.

    A lone small group keeps its own key: folding one package into itself
    would only lose its component. A fold over *cap* splits like any package.
    """
    small: dict[tuple[str, str], list[Group]] = defaultdict(list)
    kept: list[Group] = []
    for group in groups:
        if group.part is None and group.weight < floor:
            small[(group.repo, group.theme)].append(group)
        else:
            kept.append(group)
    for (repo, theme), members in sorted(small.items()):
        if len(members) == 1:
            kept.extend(members)
            continue
        units = [u for g in members for u in g.units]
        pairs = co_change.get(repo, ())
        kept.extend(_split((repo, None, theme), units, weight, cap, pairs, small=True))
    return kept


def _unique_ids(groups: list[Group]) -> list[Group]:
    """Give a group whose id another group already holds a suffix from its component.

    Two components or two repos can slug to one id (``a/b`` and ``a-b``,
    ``None`` and ``root``, a component named ``small-fixes``). The first by component
    keeps the plain id, so the common case never changes.
    """
    seen: set[str] = set()
    ordered = sorted(
        groups, key=lambda g: (g.id, g.small, g.repo, g.component or "", g.units[0]["id"])
    )
    for group in ordered:
        if group.id in seen:
            raw = f"{group.repo}|{group.component}|{group.small}".encode()
            group.id = f"{group.id}-{hashlib.sha256(raw).hexdigest()[:6]}"
        seen.add(group.id)
    return sorted(ordered, key=lambda g: g.id)


def group_units(
    units: Iterable[Unit],
    weight: Weight,
    *,
    max_package: float,
    min_package: float,
    co_change: Mapping[str, Iterable[tuple[str, str]]],
) -> list[Group]:
    """Units grouped by ``(repo, component, theme)``, split over *max_package*, folded under *min_package*."""
    keyed: dict[tuple[str, str | None, str], list[Unit]] = defaultdict(list)
    for unit in sorted(units, key=lambda u: u["id"]):
        # Knowledge units are one kind of work per component (a walkthrough, notes, a
        # second engineer's change), so a repo's knowledge units make one package.
        component = None if unit["theme"] == "knowledge" else unit.get("component") or None
        keyed[(unit["repo"], component, unit["theme"])].append(unit)
    groups: list[Group] = []
    for key in sorted(keyed, key=lambda k: (k[0], k[1] or "", k[2])):
        groups.extend(_split(key, keyed[key], weight, max_package, co_change.get(key[0], ())))
    return _unique_ids(_fold(groups, weight, max_package, min_package, co_change))
