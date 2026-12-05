"""What :mod:`.code_api` and :mod:`.code_api_jvm` share: the published package, the code surface
and the skip counters."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from repowise.core.workspace.repo_index import IndexedSymbol


@dataclass(frozen=True)
class PublishedPackage:
    """One package a repo ships, as its manifest declares it."""

    name: str  # the name the build declares
    ecosystem: str
    repo: str  # workspace alias
    manifest: str  # repo-relative POSIX path
    root: str  # repo-relative POSIX dir, "" at the repo root
    #: The files whose public symbols are the surface; ``None`` means *root*.
    entry_files: frozenset[str] | None = None
    #: ``__all__`` names defined elsewhere in the package.
    reexported: frozenset[str] = frozenset()
    #: The names an importing source writes; they can differ from ``name``.
    import_names: frozenset[str] = frozenset()
    #: For a JVM module: the Java package of each file.
    file_packages: Mapping[str, str] = field(default_factory=dict, compare=False)


@dataclass
class CodeSurface:
    """The published packages of every workspace repo, and their contracts."""

    by_repo: dict[str, list[Any]] = field(default_factory=dict)  # alias -> list[Contract]
    stats: dict[str, dict[str, int]] = field(default_factory=dict)  # alias -> counters
    #: package name -> the exported paths its contracts cover.
    members: dict[str, set[str]] = field(default_factory=dict)
    #: package name -> the Java class of a Kotlin file -> the paths of its functions.
    file_classes: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    #: package name -> an inherited method -> its supertype's module and path
    #: (:func:`.code_api_jvm.inherited`).
    inherited: dict[str, dict[str, tuple[PublishedPackage, str]]] = field(default_factory=dict)
    #: package name -> an exported path -> the overloads that share it.
    overloads: dict[str, dict[str, list[IndexedSymbol]]] = field(default_factory=dict)

    def for_repo(self, alias: str) -> list[Any]:
        return self.by_repo.get(alias, [])


def count(counts: dict[str, int], key: str) -> None:
    """Add one to the counter *key* of *counts*."""
    counts[key] = counts.get(key, 0) + 1
