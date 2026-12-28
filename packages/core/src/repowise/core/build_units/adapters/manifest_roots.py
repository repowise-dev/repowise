"""Every package root on disk, for ecosystems no specific adapter reads (Ruby, Dart ...).

The roots come from :func:`package_manifests`, which reads the language
registry's manifest names. A root whose every manifest *decided* accepts
(called with the manifest's repo-relative path) is skipped: a specific
adapter already ruled on each. These units carry no deps. Their facts, like
those of npm and Python units, are the runtimes their manifests declare
(:func:`manifest_facts`).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Collection, Iterable
from pathlib import Path

from repowise.core.build_units.model import BuildUnit, UnitFacts
from repowise.core.ingestion.declared_versions import DeclaredVersion
from repowise.core.ingestion.external_systems.npm import declared_node_engine
from repowise.core.ingestion.external_systems.pypi import declared_requires_python
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.package_roots import scan_package_manifests
from repowise.core.ingestion.resolvers.context import ResolverContext

_CACHE_KEY = "_build_unit_manifests"

# Manifest file name -> the reader of the runtime it declares.
_RUNTIME_READERS: dict[str, Callable[[Path, Path], DeclaredVersion | None]] = {
    "package.json": declared_node_engine,
    "pyproject.toml": declared_requires_python,
}


def manifest_facts(repo: Path, manifests: Iterable[str]) -> UnitFacts:
    """The runtimes the repo-relative *manifests* declare (``engines.node``, ``requires-python``)."""
    runtimes = []
    for manifest in sorted(manifests):
        reader = _RUNTIME_READERS.get(manifest.rpartition("/")[2])
        if reader is not None and (fact := reader(repo / manifest, repo)) is not None:
            runtimes.append(fact)
    return UnitFacts(runtimes=tuple(runtimes))


def _root_manifests(repo: Path) -> frozenset[str]:
    """The package manifests directly in *repo*, which the scan leaves out."""
    try:
        with os.scandir(repo) as listing:
            return frozenset(
                entry.name
                for entry in listing
                if entry.is_file() and REGISTRY.is_package_manifest(entry.name)
            )
    except OSError:
        return frozenset()


def _package_modules(repo: Path, root: str, paths: Collection[str]) -> frozenset[str]:
    """The manifest names at *root* that are modules of a Python package instead.

    A ``setup.py`` beside an ``__init__.py`` that names no packaging library is
    a module called setup (a route file, say). One that does is a flat layout.
    """
    if f"{root}/__init__.py" not in paths:
        return frozenset()
    try:
        text = (repo / root / "setup.py").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return frozenset()
    packaging = "setuptools" in text or "distutils" in text
    return frozenset() if packaging else frozenset({"setup.py"})


def package_manifests(ctx: ResolverContext) -> dict[str, frozenset[str]]:
    """Each package root (``""`` for the repo root) to its manifest filenames, scanned once per *ctx*.

    Empty without a repo path.
    """
    cached = getattr(ctx, _CACHE_KEY, None)
    if cached is not None:
        return cached
    roots: dict[str, frozenset[str]] = {}
    if ctx.repo_path is not None:
        roots = scan_package_manifests(ctx.repo_path, prune_nested_git=ctx.prune_nested_git)
        if at_root := _root_manifests(ctx.repo_path):
            roots[""] = at_root
        roots = {
            root: kept
            for root, names in roots.items()
            if (kept := names - _package_modules(ctx.repo_path, root, ctx.path_set))
        }
    setattr(ctx, _CACHE_KEY, roots)
    return roots


def units(
    ctx: ResolverContext, decided: Callable[[str], bool]
) -> list[tuple[BuildUnit, tuple[str, ...]]]:
    out: list[tuple[BuildUnit, tuple[str, ...]]] = []
    for root, names in package_manifests(ctx).items():
        if all(decided(f"{root}/{name}" if root else name) for name in names):
            continue
        manifest = min(names)
        paths = [f"{root}/{name}" if root else name for name in names]
        unit = BuildUnit(
            id=f"manifest:{root or '.'}",
            ecosystem="manifest",
            name=root.rsplit("/", 1)[-1] or ".",
            root=root,
            manifest=f"{root}/{manifest}" if root else manifest,
            source="manifest-root",
            facts=manifest_facts(ctx.repo_path, paths)
            if ctx.repo_path is not None
            else UnitFacts(),
        )
        out.append((unit, ()))
    return out
