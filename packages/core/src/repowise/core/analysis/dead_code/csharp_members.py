"""Which C# methods can stand in for each other: a type, its bases, and their members by name.

Read from the heritage of the graph and of the parsed files. ``has_method`` and
``dispatches_to`` edges are not enough: a member of a type in a braced namespace
has an id its type's id does not start, so it gets neither.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from functools import cached_property
from typing import Any

from .csharp_reachability import _heritage_names

#: One type: its declaration, or every fragment of a partial one.
TypeGroup = tuple[str, ...]

_TYPE_KINDS = frozenset({"class", "interface", "struct", "record", "enum"})
_HERITAGE = frozenset({"extends", "implements"})
#: Bases that call no member of ours by name.
_PLAIN_BASES = frozenset({"object", "Object"})
#: Collection contracts. The heritage reader drops them as built in, so the class
#: header is asked, and only for a member that could be theirs.
_COLLECTION_CONTRACT = re.compile(
    r"\b(?:IList|ICollection|IDictionary|IEnumerable|IEnumerator|IComparer|IComparable"
    r"|IEqualityComparer|IEquatable|ICloneable|IReadOnly\w+)\b"
)


def last_name(name: str | None) -> str:
    """The type's own name of a nested or namespaced *name*."""
    return re.split(r"::|\.", name or "")[-1]


class CSharpMembers:
    """The C# types of one graph and what relates their methods."""

    def __init__(
        self, graph: Any, parsed_files: Mapping[str, Any], sources: Mapping[str, bytes]
    ) -> None:
        self._graph = graph
        self._parsed = parsed_files
        self._sources = sources
        self.methods: dict[str, dict] = {}
        self._owners: dict[str, str | None] = {}
        self._types: dict[tuple[str, str], list[str]] = defaultdict(list)
        fragments: dict[str, list[str]] = defaultdict(list)
        for node, data in graph.nodes(data=True):
            if data.get("language") != "csharp" or data.get("node_type") != "symbol":
                continue
            if data.get("kind") == "method":
                self.methods[node] = data
            elif data.get("kind") in _TYPE_KINDS:
                self._types[data["file_path"], last_name(data["name"])].append(node)
                if "partial" in (data.get("modifiers") or ()):
                    # By name alone, wherever the files are: too wide a type only holds back.
                    fragments[last_name(data["name"])].append(node)
        self._group = {
            node: tuple(sorted(nodes)) for nodes in fragments.values() for node in nodes
        }

    def owner(self, node: str) -> str | None:
        """The type declaring the method *node*: the innermost of its name around it."""
        if node not in self._owners:
            self._owners[node] = self._find_owner(self.methods[node])
        return self._owners[node]

    def _find_owner(self, method: dict) -> str | None:
        line = method.get("start_line") or 0
        around = [
            node
            for node in self._types.get((method["file_path"], last_name(method.get("parent_name"))), ())
            if (self._graph.nodes[node].get("start_line") or 0) <= line
            and line <= (self._graph.nodes[node].get("end_line") or 0)
        ]
        return max(around, key=lambda n: self._graph.nodes[n]["start_line"]) if around else None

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
        # ``IBox<T> : IBox``: the parser reads a base of the type's own name as the type.
        for groups in self._by_type_name.values():
            for one in groups if len(groups) > 1 else ():
                if self._graph.nodes[one[0]].get("kind") == "interface":
                    out[one].update(groups - {one})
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
        """Each type's own bases with no edge in the graph. The heritage reader leaves out the
        common .NET ones (``Form``, ``Exception``), which run a member only by its override."""
        inside: dict[str, set[str]] = defaultdict(set)
        for child, parent, edge in self._graph.edges(data=True):
            if edge.get("edge_type") in _HERITAGE and self._is_type(parent):
                inside[child].add(last_name(self._graph.nodes[parent].get("name")))
        written = _heritage_names(self._graph, self._parsed)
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

    def is_collection(self, group: TypeGroup) -> bool:
        """Whether the header of the type, or of one below it, names a collection contract."""
        return any(
            _COLLECTION_CONTRACT.search(self._header(node))
            for one in (group, *self.below(group))
            for node in one
        )

    def _header(self, node: str) -> str:
        """What follows the first colon of a type's declaration, up to its body."""
        data = self._graph.nodes[node]
        start = (data.get("start_line") or 1) - 1
        lines = self._sources.get(data["file_path"], b"").split(b"\n")[start : start + 12]
        heading = b"\n".join(lines).decode("utf-8", "replace").partition("{")[0]
        return heading.partition(":")[2]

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
