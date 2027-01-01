"""What the unused-method pass asks about one language."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, ClassVar

from .method_families import MethodFamilies

if TYPE_CHECKING:
    from .analyzer import DeadCodeAnalyzer


class MethodRules(ABC):
    """The methods of one language, and what may run one of them with no call written."""

    families: ClassVar[type[MethodFamilies]]
    #: What a reflection call that takes a method's name is called.
    lookups: ClassVar[frozenset[str]]
    #: What puts an object into a collection of ours.
    collects: ClassVar[frozenset[str]]

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        self.ctx = ctx
        self.graph = ctx.graph
        self.members = self.families(ctx.graph, ctx._parsed_files, ctx._source_map)

    def judges(self, path: str, blob: bytes) -> bool:
        """Whether the methods of the file *path* are judged at all."""
        return True

    @abstractmethod
    def is_held(self, node: str) -> bool:
        """Whether the declaration of *node* says that something unseen may call it."""

    @abstractmethod
    def called_types(self, blob: bytes, types: AbstractSet[str]) -> AbstractSet[str]:
        """Which of *types*, all named in this file, something calls the members of by name."""

    @abstractmethod
    def answers(self, node: str, base: str) -> bool:
        """Whether *node* implements or overrides *base*, so that the two compile only together."""

    def _is_exported(self, data: dict, owner: dict) -> bool:
        """An open member of an open type in a project that ships as a package. The project
        is asked as well as ``public_api``, which marks no protected member."""
        is_open = all(one.get("visibility") in ("public", "protected") for one in (data, owner))
        file = self.graph.nodes.get(data["file_path"], {})
        return is_open and bool(data.get("public_api") or file.get("package_export"))

    def _has_outside_base(self, node: str) -> bool:
        """An instance method that code outside the repository may call through a base."""
        data = self.members.methods[node]
        inside = data.get("visibility") == "private" or "static" in (data.get("modifiers") or ())
        return not inside and bool(self.members.outside_bases(self.members.type_of(node)))
