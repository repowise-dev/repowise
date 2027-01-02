"""Manifest-based extraction of external system dependencies.

Public API:
    extract_external_systems(repo_root, manifest_paths=None) -> list[ExternalSystemRecord]

Each ecosystem-specific parser lives in its own submodule
(:mod:`.npm`, :mod:`.pypi`, :mod:`.cargo`, :mod:`.go`, :mod:`.nuget`,
:mod:`.maven`, :mod:`.gradle`, :mod:`.vcpkg`, :mod:`.conan`, :mod:`.gem`,
:mod:`.composer`, ...) and
exposes ``filenames``, ``ecosystem``, and ``parse(manifest_path, repo_root)``.
A parser that also takes versions from files that are not manifests names them
in an optional ``version_inputs``.

The extractor walks the repo (or accepts a pre-computed list of manifest
paths from the traverser) and dispatches to the matching parser. Parsers
never raise on malformed input.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from types import ModuleType
from typing import Any

from ..workspace_members import first_party_package_names
from . import (
    bazel,
    cargo,
    cmake,
    composer,
    conan,
    gem,
    go,
    gradle,
    maven,
    npm,
    nuget,
    pypi,
    vcpkg,
)
from .base import ExternalSystemRecord, ManifestParser

__all__ = [
    "ExternalSystemRecord",
    "ManifestParser",
    "affects_packages",
    "extract_external_systems",
    "is_manifest_path",
    "manifest_ecosystem",
    "manifests_in",
]

_PARSERS: tuple[ModuleType, ...] = (
    npm, pypi, cargo, go, nuget, maven, gradle, cmake, bazel, vcpkg, conan, gem, composer
)

# Map exact filename → parser module
_FILENAME_PARSERS: dict[str, ModuleType] = {
    fname: parser for parser in _PARSERS for fname in parser.filenames
}

_VERSION_INPUTS: frozenset[str] = frozenset(
    fname for parser in _PARSERS for fname in getattr(parser, "version_inputs", ())
)


# Filename patterns that match by predicate (pypi requirements*.txt, nuget
# *.csproj, Ruby *.gemspec, Gradle scripts such as ``dependencies.gradle`` a
# build applies)
def _matches_pattern(filename: str) -> ModuleType | None:
    lower = filename.lower()
    if lower.startswith("requirements") and lower.endswith(".txt"):
        return pypi
    if lower.endswith(".csproj") or lower == "packages.config":
        return nuget
    if lower.endswith(".gemspec"):
        return gem
    if gradle.is_script(Path(filename)):
        return gradle
    return None


def _parser_for(path: Path) -> ModuleType | None:
    parser = _FILENAME_PARSERS.get(path.name)
    if parser is not None:
        return parser
    return _matches_pattern(path.name)


def is_manifest_path(path: Path | str) -> bool:
    """True if ``path``'s filename is a recognised dependency manifest.

    Reuses the exact parser dispatch extraction uses, so it can never drift
    from the set of files the extractor actually parses. Only the basename
    matters. A parser's ``version_inputs`` are not manifests.
    """
    return _parser_for(Path(path)) is not None


def affects_packages(path: Path | str) -> bool:
    return is_manifest_path(path) or Path(path).name in _VERSION_INPUTS


def manifests_in(directory: Path, ecosystem: str) -> list[Path]:
    """The files directly in *directory* that *ecosystem*'s parser reads, sorted.

    The same dispatch extraction uses, for a caller that reads one folder's
    manifests (a unit's root) rather than the repo's. Empty when the folder
    cannot be listed.
    """
    try:
        files = sorted(p for p in directory.iterdir() if p.is_file())
    except OSError:
        return []
    return [p for p in files if manifest_ecosystem(p) == ecosystem]


def manifest_ecosystem(path: Path | str) -> str | None:
    """The ``ecosystem`` of the parser that reads ``path``, or ``None``."""
    parser = _parser_for(Path(path))
    return parser.ecosystem if parser is not None else None


def external_system_rows(repo_root: Path) -> list[dict[str, Any]]:
    """What :func:`extract_external_systems` finds, as the store and the pages take it."""
    return [
        {
            "name": r.name,
            "display_name": r.display_name,
            "ecosystem": r.ecosystem,
            "category": r.category,
            "io_kind": r.io_kind,
            "version": r.version,
            "declared_in": r.declared_in,
            "is_dev_dep": r.is_dev_dep,
            "package": r.package,
        }
        for r in extract_external_systems(repo_root)
    ]


def extract_external_systems(
    repo_root: Path,
    manifest_paths: Iterable[Path] | None = None,
    *,
    keep_first_party: bool = False,
) -> list[ExternalSystemRecord]:
    """Return the deduplicated list of external systems declared in ``repo_root``.

    If ``manifest_paths`` is provided, only those files are inspected (the
    traverser already walks the repo and can hand us the manifests it saw).
    Otherwise the function does its own bounded walk (depth ≤ 4) so it can be
    called standalone from tests.

    ``keep_first_party`` keeps the dependencies on the repo's own packages,
    which are no external system but are still declared dependencies (a
    change's dependency diff reads them so).
    """
    candidates = list(manifest_paths) if manifest_paths is not None else _discover(repo_root)

    records: list[ExternalSystemRecord] = []
    # Maven, Gradle, NuGet, npm and Cargo read all their manifests in one pass: a version can
    # be set in another file (a parent POM, a catalog, a Directory.Packages.props, a workspace root).
    batched: dict[ModuleType, list[Path]] = {maven: [], gradle: [], nuget: [], npm: [], cargo: []}
    for path in candidates:
        parser = _parser_for(path)
        if parser is None:
            continue
        if parser in batched:
            batched[parser].append(path)
            continue
        try:
            records.extend(parser.parse(path, repo_root))
        except Exception:  # parser bugs must not break ingestion
            continue
    for parser, paths in batched.items():
        if paths:
            with suppress(Exception):  # parser bugs must not break ingestion
                records.extend(parser.parse_many(paths, repo_root))
    if not keep_first_party:
        records = _drop_first_party(records, repo_root, candidates)
    return _deduplicate(records)


def _dist_key(name: str) -> str:
    """PEP 503 spelling, so ``repowise_core`` and ``repowise-core`` compare equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _drop_first_party(
    records: list[ExternalSystemRecord], repo_root: Path, manifest_paths: list[Path]
) -> list[ExternalSystemRecord]:
    """Drop deps on the repo's own packages: they are containers, not external systems."""
    if not records:
        return records
    own = {
        (manifest_ecosystem(filename), _dist_key(name))
        for filename, name in first_party_package_names(Path(repo_root))
    }
    ecosystems = {r.ecosystem for r in records}
    own_in: dict[str, set[str]] = {}
    if gem.ecosystem in ecosystems:
        own_in[gem.ecosystem] = {n.lower() for n in gem.own_gems(manifest_paths)}
    if composer.ecosystem in ecosystems:
        own_in[composer.ecosystem] = composer.own_packages(Path(repo_root))
    return [
        r
        for r in records
        if (r.ecosystem, _dist_key(r.name)) not in own
        and r.name.lower() not in own_in.get(r.ecosystem, ())
    ]


def _discover(repo_root: Path) -> list[Path]:
    """Walk the repo (depth ≤ 4) collecting recognised manifest files."""
    from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
    from repowise.core.ingestion.traverser import load_gitignore_spec

    seen: list[Path] = []
    root = Path(repo_root)
    # walk_repo reads no ignore files: without this, a manifest in a local
    # worktree or scratch dir that git status cannot see declared packages.
    ignore = load_gitignore_spec(root)
    # The historical depth cap was a *post-hoc* filter on an unbounded
    # ``rglob("*")`` — the walk itself still descended into everything.
    # walk_repo prunes junk dirs and nested git repos at traversal time;
    # clearing ``dirnames`` at depth 3 makes the bound real (files yielded
    # there have 4 relative parts, matching the old ``len(rel_parts) > 4``).
    # Historical skip list included target/dist/build — preserve it on top
    # of the shared never-source set.
    prune = PRUNED_DIRS | {"target", "dist", "build"}
    # Ignored directories match with a trailing slash, as git matches them.
    for dirpath, dirnames, filenames in walk_repo(
        root,
        prune_dirs=prune,
        prune=lambda d: ignore.match_file(f"{d.relative_to(root).as_posix()}/"),
    ):
        if len(dirpath.relative_to(root).parts) >= 3:
            dirnames[:] = []
        seen.extend(
            dirpath / fname
            for fname in filenames
            if _parser_for(dirpath / fname) is not None
            and not ignore.match_file((dirpath / fname).relative_to(root).as_posix())
        )
    return seen


def _deduplicate(records: list[ExternalSystemRecord]) -> list[ExternalSystemRecord]:
    """Drop duplicates keyed on (name, declared_in). Stable order."""
    out: list[ExternalSystemRecord] = []
    seen: set[tuple[str, str]] = set()
    for rec in records:
        key = (rec.name, rec.declared_in)
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out
