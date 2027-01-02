"""The C# types of a graph: partial ones are one type, and the .NET bases the heritage
reader leaves out are read from the header."""

from __future__ import annotations

import re
from collections import defaultdict
from functools import cached_property

from .method_families import MethodFamilies, TypeGroup

#: Collection contracts. The heritage reader drops them as built in, so the class
#: header is asked, and only for a member that could be theirs.
_COLLECTION_CONTRACT = re.compile(
    r"\b(?:IList|ICollection|IDictionary|IEnumerable|IEnumerator|IComparer|IComparable"
    r"|IEqualityComparer|IEquatable|ICloneable|IReadOnly\w+)\b"
)


class CSharpMembers(MethodFamilies):
    """The C# types of one graph and what relates their methods."""

    language = "csharp"
    suffix = ".cs"

    def _fragments(self) -> dict[str, TypeGroup]:
        """The fragments of each partial type, by name alone, wherever the files are: too
        wide a type only holds back."""
        fragments: dict[str, list[str]] = defaultdict(list)
        for (_, name), nodes in self._types.items():
            for node in nodes:
                if "partial" in (self._graph.nodes[node].get("modifiers") or ()):
                    fragments[name].append(node)
        return {node: tuple(sorted(nodes)) for nodes in fragments.values() for node in nodes}

    @cached_property
    def _parents(self) -> dict[TypeGroup, set[TypeGroup]]:
        out = super()._parents
        # ``IBox<T> : IBox``: the parser reads a base of the type's own name as the type.
        for groups in self._by_type_name.values():
            for one in groups if len(groups) > 1 else ():
                if self._graph.nodes[one[0]].get("kind") == "interface":
                    out[one].update(groups - {one})
        return out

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
