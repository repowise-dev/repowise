"""HarmonyOS ``module.json5`` and ``main_pages.json`` runtime entry edges.

HarmonyOS stage-model applications declare abilities (``abilities[].srcEntry``,
``extensionAbilities[].srcEntry``, ``module.srcEntry``) in ``module.json5`` and
routable ``@Entry`` pages in ``resources/base/profile/<pages>.json``. None of
these entry files are statically imported by another ``.ets`` file, so without
anchoring them to ``framework:harmonyos`` the dead-code pass would flag every
ability and standalone page as unreachable.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.fs_walk import glob_via

from ..framework_facts.platforms import HARMONYOS
from ..resolvers import ResolverContext
from ..resolvers.arkts import parse_json5
from .base import DetectionContext, FrameworkHandler, anchor_edge

if TYPE_CHECKING:
    import networkx as nx


def _has_arkts_sources(parsed_files: dict[str, Any]) -> bool:
    return any(p.endswith(".ets") for p in parsed_files)


def _resolve_module_entry(
    module_dir_rel: str,
    entry_path: str,
    path_set: set[str],
) -> str | None:
    """Resolve a ``module.json5`` relative entry like ``./ets/entryability/EntryAbility.ets``."""
    base = posixpath.normpath(posixpath.join(module_dir_rel, entry_path))
    if base in path_set:
        return base
    for ext in (".ets", ".ts"):
        if base + ext in path_set:
            return base + ext
    return None


def _iter_profile_pages(
    module_dir: Path,
    module_dir_rel: str,
    pages_ref: str,
    path_set: set[str],
) -> Iterator[str]:
    """Yield repo-relative page ``.ets`` paths named by ``$profile:<name>``."""
    if not pages_ref.startswith("$profile:"):
        return
    profile_name = pages_ref[len("$profile:") :].strip()
    if not profile_name:
        return
    profile_file = module_dir / "resources" / "base" / "profile" / f"{profile_name}.json"
    try:
        data = parse_json5(
            profile_file.read_text(encoding="utf-8", errors="ignore"), profile_file
        )
    except OSError:
        return
    srcs = data.get("src") if data else None
    if not isinstance(srcs, list):
        return
    for page in srcs:
        if isinstance(page, str) and page.strip():
            resolved = _resolve_module_entry(
                module_dir_rel, posixpath.join("ets", page.strip()), path_set
            )
            if resolved is not None:
                yield resolved


def _iter_ability_entries(
    module_cfg: dict[str, Any],
    rel_dir: str,
    path_set: set[str],
) -> Iterator[str]:
    """Yield resolved ``srcEntry`` paths for abilities declared in *module_cfg*."""
    for list_key in ("abilities", "extensionAbilities"):
        entries = module_cfg.get(list_key)
        if not isinstance(entries, list):
            continue
        for item in entries:
            src_entry = item.get("srcEntry") if isinstance(item, dict) else None
            if isinstance(src_entry, str) and src_entry.strip():
                resolved = _resolve_module_entry(rel_dir, src_entry.strip(), path_set)
                if resolved is not None:
                    yield resolved


def _iter_entries_for_manifest(
    manifest: Path,
    root: Path,
    path_set: set[str],
) -> Iterator[str]:
    """Yield every ability and page entry declared in a single ``module.json5``."""
    try:
        data = parse_json5(manifest.read_text(encoding="utf-8", errors="ignore"), manifest)
    except OSError:
        return
    module_cfg = data.get("module") if data else None
    if not isinstance(module_cfg, dict):
        return

    module_dir = manifest.parent
    try:
        rel_dir = module_dir.relative_to(root).as_posix()
    except ValueError:
        return
    rel_dir = "" if rel_dir == "." else rel_dir

    module_src = module_cfg.get("srcEntry")
    if isinstance(module_src, str) and module_src.strip():
        resolved = _resolve_module_entry(rel_dir, module_src.strip(), path_set)
        if resolved is not None:
            yield resolved

    yield from _iter_ability_entries(module_cfg, rel_dir, path_set)

    pages_ref = module_cfg.get("pages")
    if isinstance(pages_ref, str):
        yield from _iter_profile_pages(module_dir, rel_dir, pages_ref, path_set)


def _iter_manifest_entries(
    root: Path,
    ctx: ResolverContext,
    path_set: set[str],
) -> Iterator[str]:
    """Yield every ability and page entry declared in all ``module.json5`` files."""
    for manifest in glob_via(
        ctx.walk_snapshot, root, "module.json5", prune_nested_git=ctx.prune_nested_git
    ):
        yield from _iter_entries_for_manifest(manifest, root, path_set)


def _add_harmonyos_edges(graph: nx.DiGraph, path_set: set[str], ctx: ResolverContext) -> int:
    if ctx.repo_path is None:
        return 0
    root = ctx.repo_path.resolve()
    count = 0
    for target in sorted(set(_iter_manifest_entries(root, ctx, path_set))):
        count += anchor_edge(graph, HARMONYOS, target)
        node = graph.nodes.get(target)
        if node is not None:
            node["is_entry_point"] = True
    return count


class _HarmonyOSManifestHandler(FrameworkHandler):
    """Anchor abilities and pages declared in HarmonyOS ``module.json5``."""

    def detect(self, dctx: DetectionContext) -> bool:
        return _has_arkts_sources(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_harmonyos_edges(graph, path_set, ctx)


HANDLERS: list[FrameworkHandler] = [_HarmonyOSManifestHandler()]
