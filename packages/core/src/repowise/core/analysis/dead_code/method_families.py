"""Which methods of one language can stand in for each other: a type, its bases, and their
members by name.

Read from the heritage of the graph and of the parsed files. ``dispatches_to`` edges
are not enough: a base with many implementations has none, and neither has a base that
the heritage reader could not link.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from functools import cached_property
from typing import Any, ClassVar

from ...ingestion.type_names import bare_type_name

#: One type: its declaration, or every fragment of one declared in parts.
TypeGroup = tuple[str, ...]

_TYPE_KINDS = frozenset({"class", "interface", "struct", "record", "enum"})
_HERITAGE = frozenset({"extends", "implements"})
#: Bases that call no member of ours by name.
_PLAIN_BASES = frozenset({"object", "Object"})


def last_name(name: str | None) -> str:
    """The type's own name of a nested or namespaced *name*."""
    return re.split(r"::|\.", name or "")[-1]


def heritage_names(
    graph: Any, parsed_files: Mapping[str, Any], language: str, suffix: str
) -> dict[tuple[str, str], set[str]]:
    """``{(file, type name): its base type names}`` for the types of *language*.

    Read from the parsed relations as well as the graph's heritage edges: the
    resolver leaves a generic base (``IRemoteMetadataProvider<Episode,
    EpisodeInfo>``) unresolved when the name has generic and plain
    declarations, and that is exactly the plugin interface shape.
    """
    out: dict[tuple[str, str], set[str]] = {}
    for path, parsed in parsed_files.items():
        if path.endswith(suffix):
            for rel in getattr(parsed, "heritage", ()) or ():
                out.setdefault((path, rel.child_name), set()).add(bare_type_name(rel.parent_name))
    for child, parent, edge in graph.edges(data=True):
        if edge.get("edge_type") not in _HERITAGE:
            continue
        data = graph.nodes.get(child, {})
        if data.get("language") == language and data.get("name"):
            name = graph.nodes.get(parent, {}).get("name")
            if name:
                out.setdefault((data.get("file_path") or "", data["name"]), set()).add(name)
    return out


class MethodFamilies:
    """The types of one language in one graph and what relates their methods."""

    language: ClassVar[str]
    suffix: ClassVar[str]

    def __init__(
        self, graph: Any, parsed_files: Mapping[str, Any], sources: Mapping[str, bytes]
    ) -> None:
        self._graph = graph
        self._parsed = parsed_files
        self._sources = sources
        self.methods: dict[str, dict] = {}
        self._owners: dict[str, str | None] = {}
        self._types: dict[tuple[str, str], list[str]] = defaultdict(list)
        for node, data in graph.nodes(data=True):
            if data.get("language") != self.language or data.get("node_type") != "symbol":
                continue
            if data.get("kind") == "method":
                self.methods[node] = data
            elif data.get("kind") in _TYPE_KINDS:
                self._types[data["file_path"], last_name(data["name"])].append(node)
        self._group = self._fragments()

    def _fragments(self) -> dict[str, TypeGroup]:
        """The group of each type declared in more than one place."""
        return {}

    def owner(self, node: str) -> str | None:
        """The type declaring the method *node*. One outside every type has none."""
        if node not in self._owners:
            self._owners[node] = next(
                (
                    owner
                    for owner, _, edge in self._graph.in_edges(node, data=True)
                    if edge.get("edge_type") == "has_method"
                    and self._graph.nodes[owner].get("kind") in _TYPE_KINDS
                ),
                None,
            )
        return self._owners[node]

    def type_of(self, node: str) -> TypeGroup:
        owner = self.owner(node)
        return self._group.get(owner, (owner,)) if owner else ()

    @cached_property
    def _parents(self) -> dict[TypeGroup, set[TypeGroup]]:
        out: dict[TypeGroup, set[TypeGroup]] = defaultdict(set)
        for child, parent, edge in self._graph.edges(data=True):
            if edge.get("edge_type") not in _HERITAGE or not self._is_type(parent):
                continue
            pair = self._group.get(child, (child,)), self._group.get(parent, (parent,))
            if pair[0] != pair[1]:
                out[pair[0]].add(pair[1])
        # A base two types share the name of gets no edge: each could be the one.
        for child, bases in self._unlinked.items():
            for base in bases:
                out[child].update(self._by_type_name.get(base, set()) - {child})
        return out

    @cached_property
    def _by_type_name(self) -> dict[str, set[TypeGroup]]:
        out: dict[str, set[TypeGroup]] = defaultdict(set)
        for (_, name), nodes in self._types.items():
            out[name].update(self._group.get(node, (node,)) for node in nodes)
        return out

    @cached_property
    def _children(self) -> dict[TypeGroup, set[TypeGroup]]:
        out: dict[TypeGroup, set[TypeGroup]] = defaultdict(set)
        for child, parents in self._parents.items():
            for parent in parents:
                out[parent].add(child)
        return out

    @cached_property
    def _by_name(self) -> dict[tuple[TypeGroup, str], set[str]]:
        out: dict[tuple[TypeGroup, str], set[str]] = defaultdict(set)
        for node, data in self.methods.items():
            out[self.type_of(node), data["name"]].add(node)
        return out

    def above(self, group: TypeGroup) -> set[TypeGroup]:
        return _reach(self._parents, group)

    def below(self, group: TypeGroup) -> set[TypeGroup]:
        return _reach(self._children, group)

    def bases(self, node: str) -> set[str]:
        """The members a call of which may run *node*: its namesakes in every type above its own,
        and above a type below it, where a base's method answers for a sibling interface."""
        group = self.type_of(node)
        above = self.above(group).union(*map(self.above, self.below(group))) - {group}
        return {m for one in above for m in self._by_name.get((one, self.methods[node]["name"]), ())}

    def overloads(self, node: str) -> set[str]:
        """The members of the same type, name and number of parameters as *node*."""
        shape = node.partition("(")[0]
        named = self._by_name.get((self.type_of(node), self.methods[node]["name"]), set())
        return {m for m in named if m != node and m.partition("(")[0] == shape}

    def family_files(self, group: TypeGroup) -> set[str]:
        """The files that can write a member of *group* by its bare name."""
        return {
            self._graph.nodes[node]["file_path"]
            for one in (group, *self.below(group))
            for node in one
        }

    @cached_property
    def _unlinked(self) -> dict[TypeGroup, set[str]]:
        """Each type's own bases with no edge in the graph. The heritage reader leaves out
        common library ones (``Form``, ``Exception``), which run a member only by its override."""
        inside: dict[str, set[str]] = defaultdict(set)
        for child, parent, edge in self._graph.edges(data=True):
            if edge.get("edge_type") in _HERITAGE and self._is_type(parent):
                inside[child].add(last_name(self._graph.nodes[parent].get("name")))
        written = heritage_names(self._graph, self._parsed, self.language, self.suffix)
        out: dict[TypeGroup, set[str]] = defaultdict(set)
        for (path, name), bases in written.items():
            for node in self._types.get((path, last_name(name)), ()):
                missing = bases - inside.get(node, set()) - _PLAIN_BASES
                out[self._group.get(node, (node,))] |= missing
        return out

    def outside_bases(self, group: TypeGroup) -> set[str]:
        """Bases outside the repository of *group*, a type above it or one below it."""
        types = {group} | self.above(group) | self.below(group)
        types |= {up for down in self.below(group) for up in self.above(down)}
        return {base for one in types for base in self._unlinked.get(one, ())}

    def _is_type(self, node: str) -> bool:
        data = self._graph.nodes[node]
        return data.get("node_type") == "symbol" and bool(data.get("file_path"))


def _reach(edges: Mapping[TypeGroup, set[TypeGroup]], start: TypeGroup) -> set[TypeGroup]:
    seen: set[TypeGroup] = set()
    stack = list(edges.get(start, ()))
    while stack:
        one = stack.pop()
        if one not in seen:
            seen.add(one)
            stack.extend(edges.get(one, ()))
    return seen - {start}
