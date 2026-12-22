"""Uses of a type through its members."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, NamedTuple

from .symbol_rules import _TYPE_DECLARATION_KINDS

if TYPE_CHECKING:
    from .analyzer import DeadCodeAnalyzer


class _FileMembers(NamedTuple):
    """The symbols of one file by the name of their parent type, and how many
    types of the file bear each name."""

    by_parent: dict[str, list[str]]
    type_names: Counter[str]


class TypeMembers:
    """The members of each type, found by name: a nested type's have no
    ``has_method`` edge, as its id holds the name of the type around it."""

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        self._ctx = ctx
        self._graph = ctx.graph
        self._files: dict[str, _FileMembers] = {}

    def used(self, node: str, file_path: str, name: str) -> bool:
        """Whether code outside the type *node* calls a member of it.

        A generated type, such as a Lombok builder, has no constructor call
        and no name in the source for a use of the type itself to land on.
        Only a call counts: an override's dispatch edge is no use of its
        class. A member's id names its parent by simple name alone, so a name
        that two types of the file bear settles nothing.
        """
        members = self._of_file(file_path)
        if members.type_names[name] != 1:
            return False
        return any(
            self._graph.get_edge_data(pred, member, {}).get("edge_type") == "calls"
            and not self._ctx._is_self_use(pred, node)
            for member in members.by_parent.get(name, ())
            for pred in self._graph.predecessors(member)
        )

    def _of_file(self, file_path: str) -> _FileMembers:
        """The members of *file_path*, read once per file."""
        if file_path not in self._files:
            members: dict[str, list[str]] = {}
            type_names: Counter[str] = Counter()
            prefix = file_path + "::"
            successors = self._graph.successors(file_path) if self._graph.has_node(file_path) else ()
            for symbol in successors:
                data = self._graph.nodes[symbol]
                if data.get("kind") in _TYPE_DECLARATION_KINDS:
                    type_names[data.get("name", "")] += 1
                scope = symbol[len(prefix) :].split("::") if symbol.startswith(prefix) else []
                if len(scope) > 1:
                    members.setdefault(scope[-2], []).append(symbol)
            self._files[file_path] = _FileMembers(members, type_names)
        return self._files[file_path]
