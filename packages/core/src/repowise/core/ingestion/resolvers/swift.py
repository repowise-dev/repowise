"""Swift import resolution."""

from __future__ import annotations

from pathlib import PurePosixPath

from ..languages.apple_frameworks import APPLE_MODULES
from .context import ResolverContext
from .swift_spm import resolve_via_swift_targets


def _first_file_by_folder(ctx: ResolverContext) -> dict[str, str]:
    """Lower-cased folder name -> its first ``.swift`` file, built once per context.

    Most Swift imports name a system module (``Foundation``), so without the
    index nearly every import walks the whole repo to find no folder.
    """
    index: dict[str, str] | None = getattr(ctx, "_swift_folders", None)
    if index is None:
        index = {}
        for p in ctx.sorted_paths:
            if p.endswith(".swift"):
                index.setdefault(PurePosixPath(p).parent.name.lower(), p)
        ctx._swift_folders = index  # type: ignore[attr-defined]
    return index


def resolve_swift_import(module_path: str, importer_path: str, ctx: ResolverContext) -> str | None:
    """Resolve a Swift import to a repo-relative file path."""
    parts = module_path.split(".")
    local = parts[-1]

    # Package.swift target → directory mapping (SPM is the dominant way Swift
    # apps are structured today; consult before stem matching).
    spm_match = resolve_via_swift_targets(module_path, ctx)
    if spm_match is not None:
        return spm_match

    # A framework of the SDK, never the repo's folder or file of that name.
    if parts[0] in APPLE_MODULES:
        return ctx.add_external_node(module_path)

    # Try stem lookup
    result = ctx.stem_lookup(local.lower())
    if result and result.endswith(".swift"):
        return result

    # Look for directory matching module name
    in_folder = _first_file_by_folder(ctx).get(module_path.lower())
    return in_folder or ctx.add_external_node(module_path)
