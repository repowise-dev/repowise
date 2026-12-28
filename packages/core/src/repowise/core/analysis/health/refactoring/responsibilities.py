"""Separable responsibilities inside a connected god class.

LCOM4 splits a class only where its methods share nothing. A large service
built by constructor injection is rarely like that: a few dependencies (the
main repository, a cache, the settings) reach most methods, so the methods form
one component even when the class plainly does several jobs. Its tier prices,
its pictures and its warehouse stock each sit on their own repository and call
nothing else in the class.

This module finds those jobs. It partitions the class's methods with the shared
seeded community detection (the one Split File uses), over a graph where two
methods are tied by each field they share, weighted by how few methods use that
field, and by a call between them. A community is a responsibility to extract
only when moving it out keeps the code compiling and behaving the same:

- it owns state: at least one field that no method left behind uses;
- every field it shares with the rest is fixed after construction (``final``,
  ``readonly``, ``val``), so both classes can hold the same dependency;
- it calls no method that stays behind (methods that stay may call into it,
  through the new class);
- it has enough methods to be a class, and it is not the group around the
  class's most-used field, which is what stays;
- it holds no method bound to the class (``ClassComplexity.pinned_methods``)
  or using it beyond its instance fields (``self_bound``).

The detector only asks this of a class that extends no other class and is not
nested in one (inherited and outer members are used by bare name where this
pass cannot see them), and the partition as a whole must separate cleanly
(modularity), as Split File demands of a file.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: The partition must separate at least this cleanly (Newman modularity over
#: the weighted method graph), the bar Split File holds a file to.
MIN_MODULARITY = 0.30

#: A responsibility worth its own class has at least this many methods.
MIN_GROUP_METHODS = 3

#: Weight of a call between two methods, beside a shared field's ``1 / users``.
_CALL_WEIGHT = 1.0


@dataclass(frozen=True)
class Responsibility:
    """One group to move into a class of its own."""

    methods: list[str]
    #: Fields only this group uses: they move with it.
    fields: list[str]
    #: Fixed fields it shares with what stays: both classes hold them.
    shared: list[str]
    #: Methods that stay and call into the group, through the new class.
    callers: list[str]


def separable_responsibilities(cls: Any) -> tuple[float, list[Responsibility]]:
    """``(modularity, responsibilities)`` for a connected class.

    Empty when the class carries no per-method facts or does not separate
    cleanly.
    """
    uses = _merged_uses(getattr(cls, "member_use", ()) or ())
    if len(uses) < 2 * MIN_GROUP_METHODS:
        return 0.0, []
    graph = _method_graph(uses)
    groups, modularity = _communities(graph)
    if modularity < MIN_MODULARITY or len(groups) < 2:
        return modularity, []
    fixed = frozenset(getattr(cls, "fixed_fields", ()) or ())
    core = _core_group(groups, uses)
    order = _source_order(cls, uses)
    pinned = held_methods(cls)
    found = [
        r
        for g in groups
        if g is not core
        and not g & pinned
        and (r := _responsibility(g, uses, fixed, order)) is not None
    ]
    found.sort(key=lambda r: order[r.methods[0]])
    return modularity, found


def held_methods(cls: Any) -> frozenset[str]:
    """Methods that cannot leave the class: bound to it (``pinned_methods``)
    or using it beyond its instance fields (``self_bound``)."""
    pinned = getattr(cls, "pinned_methods", ()) or ()
    return frozenset(pinned) | frozenset(getattr(cls, "self_bound", ()) or ())


def _source_order(cls: Any, uses: dict[str, Any]) -> dict[str, tuple[int, str]]:
    """Each method's first line, so a group reads top to bottom."""
    lines: dict[str, int] = {}
    for m in getattr(cls, "methods", []) or []:
        lines[m.name] = min(lines.get(m.name, m.start_line), m.start_line)
    return {name: (lines.get(name, 0), name) for name in uses}


def _core_group(
    groups: list[frozenset[str]], uses: dict[str, tuple[set[str], set[str]]]
) -> frozenset[str]:
    """The group that stays as the class: the one with the most users of the
    class's most-used field (its central state), else the largest."""
    users: dict[str, int] = {}
    for fields, _calls in uses.values():
        for f in fields:
            users[f] = users.get(f, 0) + 1
    hub = min(users, key=lambda f: (-users[f], f)) if users else None

    def weight(g: frozenset[str]) -> tuple[int, int, list[str]]:
        held = sum(1 for m in g if hub in uses[m][0]) if hub else 0
        return (held, len(g), sorted(g))

    return max(groups, key=weight)


def _merged_uses(member_use: Any) -> dict[str, tuple[set[str], set[str]]]:
    """``{method: (fields, calls)}`` with overloads merged: a bare call cannot
    say which overload it reaches, so they move together. Source order."""
    merged: dict[str, tuple[set[str], set[str]]] = {}
    for use in member_use:
        fields, calls = merged.setdefault(use.name, (set(), set()))
        fields.update(use.fields)
        calls.update(use.calls)
    return merged


def _method_graph(uses: dict[str, tuple[set[str], set[str]]]) -> Any:
    import networkx as nx

    users: dict[str, int] = {}
    for fields, _calls in uses.values():
        for f in fields:
            users[f] = users.get(f, 0) + 1
    graph = nx.Graph()
    graph.add_nodes_from(uses)
    names = list(uses)
    for i, a in enumerate(names):
        fa, ca = uses[a]
        for b in names[i + 1 :]:
            fb, cb = uses[b]
            weight = sum(1.0 / users[f] for f in fa & fb)
            if b in ca or a in cb:
                weight += _CALL_WEIGHT
            if weight:
                graph.add_edge(a, b, weight=weight)
    return graph


def _communities(graph: Any) -> tuple[list[frozenset[str]], float]:
    """The shared seeded partition of *graph* and its modularity."""
    import networkx as nx

    from repowise.core.analysis.communities import _partition

    if graph.number_of_edges() == 0:
        return [], 0.0
    assignment, _algorithm = _partition(graph)
    by_id: dict[Any, set[str]] = {}
    for node in graph.nodes():
        # A node the partitioner dropped (Leiden can omit isolates) is its own group.
        by_id.setdefault(assignment.get(node, ("isolate", node)), set()).add(node)
    groups = [frozenset(g) for g in by_id.values()]
    return groups, nx.community.modularity(graph, groups, weight="weight")


def _responsibility(
    group: frozenset[str],
    uses: dict[str, tuple[set[str], set[str]]],
    fixed: frozenset[str],
    order: dict[str, tuple[int, str]],
) -> Responsibility | None:
    if len(group) < MIN_GROUP_METHODS:
        return None
    inside: set[str] = set().union(*(uses[m][0] for m in group))
    outside: set[str] = set().union(*(uses[m][0] for m in uses if m not in group))
    own, shared = inside - outside, inside & outside
    calls_out = set().union(*(uses[m][1] for m in group)) - group
    if not own or shared - fixed or calls_out:
        return None
    callers = sorted((m for m in uses if m not in group and uses[m][1] & group), key=order.__getitem__)
    return Responsibility(
        methods=sorted(group, key=order.__getitem__),
        fields=sorted(own),
        shared=sorted(shared),
        callers=callers,
    )


__all__ = ["MIN_MODULARITY", "Responsibility", "held_methods", "separable_responsibilities"]
