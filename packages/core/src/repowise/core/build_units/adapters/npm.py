"""npm, yarn and pnpm workspace members from the TypeScript resolver's workspace reader."""

from __future__ import annotations

from collections.abc import Container
from typing import Any

from repowise.core.build_units.adapters import Found
from repowise.core.build_units.adapters.manifest_roots import manifest_facts
from repowise.core.build_units.model import BuildUnit, UnitFacts
from repowise.core.ingestion.framework_facts import NPM_DEP_FIELDS
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.ts_workspace import (
    _parsed_package_jsons,
    get_or_build_workspace_info,
)


def members_in(manifest: dict[str, Any], members: Container[str]) -> set[str]:
    """The *members* a decoded ``package.json`` depends on, in any dependency field."""
    return {
        dep
        for key in NPM_DEP_FIELDS
        if isinstance(manifest.get(key), dict)
        for dep in manifest[key]
        if dep in members
    }


def units(ctx: ResolverContext) -> Found:
    members = get_or_build_workspace_info(ctx)
    if not members:
        return Found([])
    manifests = dict(_parsed_package_jsons(ctx))

    out: list[tuple[BuildUnit, tuple[str, ...]]] = []
    for name, info in members.items():
        member_dir: str = info["dir"]
        root = "" if member_dir == "." else member_dir
        data = manifests.get(member_dir) or {}
        manifest = f"{root}/package.json" if root else "package.json"
        unit = BuildUnit(
            id=f"npm:{name}",
            ecosystem="npm",
            name=name,
            root=root,
            manifest=manifest,
            source="npm-workspace",
            deps=tuple(f"npm:{dep}" for dep in members_in(data, members)),
            facts=manifest_facts(ctx.repo_path, [manifest]) if ctx.repo_path else UnitFacts(),
        )
        out.append((unit, ()))
    # The workspace declaration rules on every package.json it could read: a
    # non-member is a fixture, template or separately installed tool.
    member_dirs = {info["dir"] for info in members.values()}
    ruled_out = frozenset(
        "package.json" if d == "." else f"{d}/package.json"
        for d in manifests
        if d not in member_dirs
    )
    return Found(out, ruled_out)
