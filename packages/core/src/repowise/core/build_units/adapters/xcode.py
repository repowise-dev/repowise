from __future__ import annotations

import posixpath
from collections import Counter
from collections.abc import Iterator
from functools import partial
from pathlib import Path

import structlog

from repowise.core.build_units.adapters import Found
from repowise.core.build_units.model import BuildUnit
from repowise.core.fs_walk import glob_via
from repowise.core.ingestion.package_roots import FLUTTER_HOST_DIRS, _is_flutter_app
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.xcode_project import (
    XcodeTarget,
    has_compiled_suffix,
    read_targets,
)
from repowise.core.ingestion.traverser import FileTraverser

log = structlog.get_logger(__name__)

_PROJECT_FILE = "project.pbxproj"
_PROJECT_SUFFIX = ".xcodeproj"
_SWIFT_PACKAGE_MANIFEST = "Package.swift"


def _in_flutter_host(root: Path, project: Path) -> bool:
    return any(
        folder.name in FLUTTER_HOST_DIRS and _is_flutter_app(root / folder.parent)
        for folder in project.parents
    )


def _projects(ctx: ResolverContext, root: Path) -> Iterator[str]:
    found = sorted(
        path.parent.relative_to(root)
        for path in glob_via(
            ctx.walk_snapshot, root, _PROJECT_FILE, prune_nested_git=ctx.prune_nested_git
        )
        if path.parent.name.endswith(_PROJECT_SUFFIX)
    )
    if not found:
        return
    traverser = FileTraverser(
        root,
        include_submodules=not ctx.prune_nested_git,
        include_nested_repos=not ctx.prune_nested_git,
    )
    for project in found:
        if traverser.dir_chain_skipped(project) or _in_flutter_host(root, project):
            continue
        if traverser.kept_files(project.as_posix(), [_PROJECT_FILE]):
            yield project.as_posix()


def _text(root: Path, path: str) -> str:
    if path.startswith(("../", "/")) or Path(path).is_absolute():
        return ""
    try:
        return (root / path).read_text(encoding="utf-8", errors="ignore")
    except (OSError, ValueError):
        return ""


def _files(target: XcodeTarget, ctx: ResolverContext, compiled: list[str]) -> tuple[str, ...]:
    files = target.sources & ctx.path_set
    if target.folders:
        files |= {path for path in compiled if target.compiles_source(path)}
    return tuple(sorted(files))


def _project_claims(
    project: str, targets: list[XcodeTarget], ctx: ResolverContext, compiled: list[str]
) -> Iterator[tuple[BuildUnit, tuple[str, ...]]]:
    native = [target for target in targets if target.native]
    named = Counter(target.name for target in native)
    files = {target.id: _files(target, ctx, compiled) for target in native}
    ids = {
        target.id: f"xcode:{project}:{target.name}"
        + (f"#{target.id}" if named[target.name] > 1 else "")
        for target in native
        if files[target.id]
    }
    for target in native:
        if target.id not in ids:
            continue
        unit = BuildUnit(
            id=ids[target.id],
            ecosystem="xcode",
            name=target.name,
            root=posixpath.dirname(project),
            manifest=f"{project}/{_PROJECT_FILE}",
            source="xcodeproj",
            deps=tuple(sorted(ids[other] for other in target.depends_on if other in ids)),
        )
        yield unit, files[target.id]


def units(ctx: ResolverContext) -> Found:
    if ctx.repo_path is None:
        return Found([])
    compiled = [path for path in ctx.path_set if has_compiled_suffix(path)]
    if all(posixpath.basename(path) == _SWIFT_PACKAGE_MANIFEST for path in compiled):
        return Found([])
    root = ctx.repo_path.resolve()
    read = partial(_text, root)
    claims: list[tuple[BuildUnit, tuple[str, ...]]] = []
    for project in _projects(ctx, root):
        try:
            claims += list(_project_claims(project, read_targets(project, read), ctx, compiled))
        except Exception as exc:
            log.warning("build_units_xcode_project_unreadable", project=project, error=str(exc))
    return Found(claims)
